#!/usr/bin/env python3
"""Diagnose a partner email from a file, and print the reply draft.

No Gmail, no LLM, no OCR -- everything here is deterministic and offline. Point
it at a saved email and read the draft it would have created.

    python scripts/diagnose_file.py samples/example_thread.txt
    python scripts/diagnose_file.py samples/example_thread.txt --json

Multi-message threads: separate messages with a line of five or more dashes.
Prefix a message with `[support]` on its own first line to mark it as one of our
own replies, so it is excluded from evidence.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.apidocs.registry import EndpointRegistry
from app.config.settings import Settings
from app.diagnosis.advisories import AdvisoryRegistry
from app.diagnosis.engine import diagnose
from app.drafting.drafter import build_draft, build_multi_draft
from app.emailing.filesystem import FilesystemProvider
from app.evidence.normalizer import normalize_calls, normalize_messages
from app.evidence.repair import known_api_names
from app.pipeline.environment import context_for
from app.pipeline.factory import partner_repository, provisioning_store


def load_thread(path: Path, account: str = ""):
    """Read a saved email through the same provider the pipeline uses.

    One reader, not two: a second implementation here would drift from the one
    that actually runs.
    """
    provider = FilesystemProvider(
        path, our_addresses={account} if account else set()
    )
    return provider, provider.get_thread(path.stem)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path, help="a saved partner email")
    parser.add_argument("--json", action="store_true", help="print the diagnosis as JSON")
    parser.add_argument("--env", default=".env", help="path to the .env file")
    # The same override `run_pipeline.py` carries. Without it a thread on an
    # endpoint under an our-end advisory prints only the refusal, which is the
    # correct pipeline behaviour but leaves no way to read the reply a human is
    # now expected to send. With it, the advisory branch of the template runs.
    parser.add_argument(
        "--allow-our-end",
        action="store_true",
        help="draft even under an our-end advisory, as run_pipeline.py's flag does",
    )
    args = parser.parse_args()

    if not args.path.exists():
        print(f"no such file: {args.path}", file=sys.stderr)
        return 1

    settings = Settings.load(args.env)
    registry = EndpointRegistry.load(settings.bundle_path)
    # `context_for` defaults this to `AdvisoryRegistry.empty()`, and this
    # tool used to take that default -- so a thread on an endpoint we know
    # to be down replayed here as a tidy list of partner corrections, while
    # a real run refused it and handed it to a human. `factory.py` loads the
    # registry for the pipeline; the docstring above promises this tool
    # cannot disagree with a real run, so it loads the same one.
    advisories = AdvisoryRegistry.load()

    _provider, thread = load_thread(args.path, settings.gmail_account)
    # The same API-name vocabulary the orchestrator supplies, for the same
    # reason it loads the same advisory registry: this tool exists to show what
    # a real run would do, so an OCR-mangled path segment has to be repaired
    # here exactly as it is there.
    prefixes = known_api_names(
        settings.staging_version_prefix, settings.production_version_prefix
    )
    request, response = normalize_messages(
        list(thread.messages), registry.endpoints(), prefixes
    )
    # Same classification the pipeline uses, so this tool cannot disagree with
    # what a real run would do -- including which partner a production request
    # is judged against.
    context = context_for(
        thread=thread,
        request=request,
        response=response,
        settings=settings,
        registry=registry,
        partners=partner_repository(settings),
        provisioning=provisioning_store(settings),
        advisories=advisories,
    )
    result = diagnose(context)

    # D2. The pipeline answers a bulk audit call by call, and this tool exists
    # to show what a real run would do -- so it has to take the same branch. It
    # used to print the fused single-call diagnosis for a thread the pipeline
    # would never diagnose that way, which is the disagreement the comment
    # above says must not happen.
    calls = _each_call(thread, registry, settings, context, advisories, prefixes)
    if calls is not None:
        if args.json:
            print("[" + ",\n".join(r.to_json() for _c, r in calls) + "]")
            return 0
        _print_each_call(thread, calls, allow_our_end=args.allow_our_end)
        return 0

    draft = build_draft(
        context, result, subject=thread.subject, allow_our_end=args.allow_our_end
    )

    if args.json:
        print(result.to_json())
        return 0

    _print(thread, context, result, draft)
    return 0


def _each_call(thread, registry, settings, context, advisories, prefixes=()):
    """One context and diagnosis per call, or ``None`` for an ordinary ticket."""
    if context.request.distinct_calls < 2:
        return None
    split = normalize_calls(list(thread.messages), registry.endpoints(), prefixes)
    if len(split) < 2:
        return None
    calls = []
    for call_request, call_response in split:
        call_context = context_for(
            thread=thread,
            request=call_request,
            response=call_response,
            settings=settings,
            registry=registry,
            partners=partner_repository(settings),
            provisioning=provisioning_store(settings),
            advisories=advisories,
        )
        calls.append((call_context, diagnose(call_context)))
    return calls


def _print_each_call(thread, calls, *, allow_our_end: bool = False) -> None:
    rule = "=" * 74
    print(rule)
    print(f"THREAD   {thread.thread_id}  ({len(thread.messages)} message(s))")
    print(f"SUBJECT  {thread.subject}")
    print(f"CALLS    {len(calls)}  — answered separately, as the pipeline does")
    print(rule)
    for number, (call_context, call_result) in enumerate(calls, start=1):
        print(f"\n--- call {number} " + "-" * 58)
        print(f"  url      : {call_context.request.url}")
        print(f"  method   : {call_context.request.method}")
        print(f"  endpoint : {call_context.endpoint_path}  [{call_context.endpoint_status}]")
        if call_context.response:
            print(f"  response : HTTP {call_context.response.http_status}")
        for issue in call_result.issues:
            print(f"  [{issue.confidence:<11}] {issue.rule_id:<28} {issue.field_name}")
    draft = build_multi_draft(
        calls, subject=thread.subject, allow_our_end=allow_our_end
    )
    print("\n" + "=" * 74)
    if not draft.should_create:
        print(f"REFUSED  {draft.refusal_code}: {draft.refused_reason}")
        return
    print(f"DRAFT REPLY   subject: {draft.subject}")
    print("=" * 74)
    print(draft.body)


def _print(thread, context, result, draft) -> None:
    rule = "=" * 74
    print(rule)
    print(f"THREAD   {thread.thread_id}  ({len(thread.messages)} message(s))")
    print(f"SUBJECT  {thread.subject}")
    print(rule)
    print("\nWHAT WE EXTRACTED")
    print(f"  environment : {context.environment.detected}  ({context.environment.reason})")
    print(f"  url         : {context.request.url}")
    print(f"  method      : {context.request.method}")
    print(f"  endpoint    : {context.endpoint_path}  [{context.endpoint_status}]")
    print(f"  headers     : {', '.join(context.request.header_names()) or '(none)'}")
    print(f"  body fields : {', '.join(k for k, _ in context.request.body) or '(none)'}")
    if context.response:
        print(f"  response    : HTTP {context.response.http_status}")
    if context.endpoint and context.endpoint.docs_url:
        print(f"  docs        : {context.endpoint.docs_url}")

    if result.checks:
        print(
            f"\n{context.profile.name.upper()} CREDENTIAL CHECKS  "
            "(all are checked on every request)"
        )
        for check in result.checks:
            print(f"  {check.label:<22} {check.status}")

    print(f"\nDIAGNOSIS  ({len(result.issues)} issue(s), docs {result.docs_version})")
    for issue in result.issues:
        print(f"  [{issue.confidence:<11}] {issue.rule_id:<28} {issue.field_name}")
        if issue.provided_value is not None or issue.expected_value is not None:
            print(f"                 provided={issue.provided_value!r} "
                  f"expected={issue.expected_value!r}")
    if result.missing_information:
        print("\n  missing information:")
        for note in result.missing_information:
            print(f"    - {note}")

    print("\nORIGINAL REQUEST (as the partner sent it)")
    print(_indent(draft.curls.original))

    if draft.curls.corrected:
        print("\nCORRECTED REQUEST")
        print(_indent(draft.curls.corrected))

    print(f"\n{rule}")
    if not draft.should_create:
        print(f"NO DRAFT CREATED — {draft.refused_reason}")
        print(rule)
        return
    print(f"DRAFT REPLY   subject: {draft.subject}")
    print(rule)
    print(draft.body)
    print(rule)
    print("This is a DRAFT. Nothing has been sent.")
    print(rule)


def _indent(text: str) -> str:
    return "\n".join(f"    {line}" for line in text.splitlines())


if __name__ == "__main__":
    raise SystemExit(main())
