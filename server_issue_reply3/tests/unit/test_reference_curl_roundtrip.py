"""Every generated command, parsed back by this project's own extractor.

The plan's verification step was to run each command against staging. With
placeholder credentials that proves very little -- every call returns an
authentication error, which is the same answer for a correct path and a wrong
one. What actually needs proving is that the **URL, the method and the field
set** are right, and that is answerable offline and deterministically: parse
the command back with the same extractor that reads a partner's cURL, and check
it round-trips to the endpoint it was built from.

Stronger than a network probe, and it runs in CI without touching a shared
environment.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.apidocs.registry import EndpointRegistry
from app.apidocs.renamed_fields import real_names
from app.curlgen.reference import build_reference_curl
from app.domain.models import Message
from app.evidence.normalizer import normalize_messages
from tests.conftest import make_prod_profile

BUNDLE = Path("knowledge/eps_bundle.json")
needs_bundle = pytest.mark.skipif(not BUNDLE.exists(), reason="pinned bundle not present")


@pytest.fixture(scope="module")
def pinned() -> EndpointRegistry:
    return EndpointRegistry.load(BUNDLE)


def _roundtrip(spec, registry):
    profile = make_prod_profile()
    command = build_reference_curl(spec, profile, field_values=registry.field_values)
    request, _ = normalize_messages(
        [Message(message_id="m", body=command)], registry.endpoints(), ()
    )
    return command, request


@needs_bundle
def test_every_command_parses_back_to_its_own_endpoint(pinned: EndpointRegistry):
    """Path and method survive the round trip, on all 101.

    A command whose path does not resolve is a 404 waiting to happen, and one
    whose method is dropped is the `--request POST` under a "please use GET"
    instruction this codebase already records.
    """
    failures: list[str] = []
    pinned_registry = pinned
    for spec in pinned.endpoints():
        _, request = _roundtrip(spec, pinned)
        parsed = request.parsed_url()
        if parsed is None or not parsed.path:
            failures.append(f"{spec.slug}: URL did not parse")
            continue
        # The command carries the profile's version prefix; the documentation
        # states the bare path. And a templated segment is a placeholder in the
        # command, so the comparison has to go through the registry's own
        # template matching rather than string equality -- which is the whole
        # reason `resolve_path` exists.
        bare = parsed.path
        prefix = make_prod_profile().version_prefix
        if bare.startswith(prefix):
            bare = bare[len(prefix) :] or "/"
        resolved = {s.slug for s in pinned_registry.resolve_path(bare)}
        if spec.slug not in resolved:
            failures.append(
                f"{spec.slug}: path {bare} resolves to {resolved or 'nothing'}"
            )
        if (request.method or "").upper() != spec.method.upper():
            failures.append(f"{spec.slug}: method {request.method} is not {spec.method}")
    assert not failures, "\n".join(failures)


@needs_bundle
def test_no_required_field_is_lost_in_the_round_trip(pinned: EndpointRegistry):
    """What the contract requires is what the parsed command carries.

    This is the assertion the findings-driven builder cannot make. `missing_from`
    answers it against a request we *built*; this answers it against the command
    as a **reader** sees it, which is what a partner will actually run.
    """
    failures: list[str] = []
    for spec in pinned.endpoints():
        if spec.is_multipart():
            continue  # the JSON part is one field to the extractor; covered below
        _, request = _roundtrip(spec, pinned)
        # A `<your initiator_id>` value is a placeholder, so since 2026-09-24
        # the reader records the field as *declared* -- sent, value not shown
        # -- rather than as a value. Still carried, which is what this asks.
        carried = (
            {name for name, _ in request.body}
            | set(request.query_params())
            | set(request.declared_body)
        )
        for param in spec.required_params():
            if param.location == "path":
                continue  # a path parameter is a slot in the URL, not a field
            # A field the API reads under another name is carried under that
            # name (`app/apidocs/renamed_fields.py`): pan-advanced's `pan`.
            if param.name not in carried and real_names(spec.slug).get(param.name) not in carried:
                failures.append(f"{spec.slug}: {param.name} ({param.location}) lost")
    assert not failures, "\n".join(failures)


@needs_bundle
def test_the_multipart_command_keeps_its_file_parts(pinned: EndpointRegistry):
    """The one endpoint of 101 that takes `multipart/form-data`."""
    spec = next(e for e in pinned.endpoints() if e.is_multipart())
    command, _ = _roundtrip(spec, pinned)
    for param in spec.file_params():
        assert f"--form '{param.name}=@" in command, param.name
    assert "content-type: multipart" not in command.lower(), "curl owns the boundary"


@needs_bundle
def test_no_command_carries_a_credential_value(pinned: EndpointRegistry):
    """Read back as a partner's request, no command supplies a real secret."""
    profile = make_prod_profile()
    for spec in pinned.endpoints():
        command, _ = _roundtrip(spec, pinned)
        secret = profile.access_key.reveal()
        assert not secret or secret not in command
        for header in ("developer_key", "secret-key"):
            assert f"{header}: <your {header}>" in command, f"{spec.slug}/{header}"


@needs_bundle
def test_our_own_reference_command_passes_our_own_type_rule(pinned: EndpointRegistry, profile):
    """A documented object or array travels as one, not as a JSON string.

    `_value_for` serialised every dict and list, so `pan-bulk-verify` sent
    `"entries": "[{...}]"` -- and read back as a partner's request, this
    project's own `PAYLOAD.TYPE` reported the command we had just handed out.
    Diagnosed as a real ticket would be, on every endpoint.
    """
    from app.diagnosis.context import build_context
    from app.diagnosis.engine import diagnose
    from app.diagnosis.registry import registry_for

    failures: list[str] = []
    for spec in pinned.endpoints():
        command = build_reference_curl(spec, profile, field_values=pinned.field_values)
        request, response = normalize_messages(
            [Message(message_id="m", body=f"Hi\n\n{command}\n")], pinned.endpoints(), ()
        )
        context = build_context(
            request=request, profile=profile, registry=pinned, response=response
        )
        result = diagnose(context, registry_for("staging"))
        failures += [
            f"{spec.slug}: {issue.field_name} {issue.provided_value}"
            for issue in result.issues
            if issue.rule_id == "PAYLOAD.TYPE"
        ]
    assert not failures, "\n".join(failures)


@needs_bundle
def test_the_multipart_part_does_not_encode_an_object_twice(pinned: EndpointRegistry):
    spec = next(e for e in pinned.endpoints() if e.is_multipart())
    command, _ = _roundtrip(spec, pinned)
    assert '"office_address":{' in command
    assert '\\"' not in command, "an object was serialised into a string inside the part"
