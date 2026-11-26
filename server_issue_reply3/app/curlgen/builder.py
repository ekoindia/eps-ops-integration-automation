"""Build the original and corrected cURL, in Python.

The LLM is not involved. It may later re-word the prose around these blocks, but
the commands themselves are generated deterministically, because a partner is
going to copy and run them.

Two rules govern the corrected command:

* only ``CONFIRMED`` findings change a value. A ``LIKELY`` finding is explained
  in words instead -- silently "fixing" something we are not sure about is worse
  than saying we are unsure;
* nothing is invented. A value we do not have becomes a visible placeholder and
  is listed as missing information.
"""

from __future__ import annotations

import copy
import json
import math
import re
import urllib.parse
from dataclasses import dataclass
from typing import Any

from app.config.environments import (
    CREDENTIALS,
    FORM_ENCODED,
    credential_spec,
    looks_masked,
)
from app.diagnosis.context import DiagnosisContext
from app.diagnosis.models import DiagnosisResult
from app.diagnosis.rules.authentication import is_sandbox_value
from app.diagnosis.rules.payload import LOOKUP_ID_FIELDS
from app.domain.enums import Confidence, IssueCategory, ValidationStatus
from app.domain.models import NormalizedRequest

PLACEHOLDER = "<please supply>"

#: The name of the ``form-data`` part that carries every non-file field, for a
#: multipart endpoint.
#:
#: **Tagged BUSINESS_RULE, like port 25002 and the eKYC wadh.** The published
#: bundle says only "every non-file field travels as one JSON object in a single
#: `form-data` part" and never names the part;
#: ``docs/API_Integration_Guide.txt`` names it outright, in its own worked
#: sample: ``--form 'form-data={...}'``. Without the name, the corrected command
#: cannot be run, which is the one thing this builder exists to prevent.
MULTIPART_JSON_PART = "form-data"

#: A file part the partner has to point at their own file.
def _file_placeholder(name: str) -> str:
    return f"@/path/to/{name}.jpg"


#: What goes in the corrected command's ``secret-key`` in production.
#:
#: **A real computed signature must never be written into a reply.** We can
#: derive one -- that is how the signature rule reaches a verdict -- but a draft
#: carrying a working signature puts a usable credential derivation into an
#: email thread, and a partner copying it would send a request signed with a
#: timestamp that is already stale. The command is meant to be edited before it
#: is run, so it says so.
SIGN_HERE = "<generate from your Authenticator Key and this timestamp>"

#: The three secrets `AUTH.SANDBOX_CREDENTIAL` replaces **unconditionally** once
#: it has fired. They are what the finding is about, and the evidence is often a
#: screenshot -- one OCR-dropped character is enough to stop a value equalling
#: the constant it plainly is, and a command that reprints two UAT keys and
#: keeps the third is worse than one that keeps all three.
_SANDBOX_SECRETS = frozenset(
    {"developer_key", "secret_key", "secret_key_timestamp", "auth_key"}
)

#: The identity fields, replaced **only where the value really is the UAT
#: constant**. Neither is secret and neither proves an environment -- which is
#: why they are not in `_SANDBOX_PROVING` -- but that is a different question
#: from whether a *production* command may reprint them. It may not: a partner
#: who changed the URL and nothing else is carrying the sandbox `initiator_id`
#: and the sandbox `user_code` as well, and a "corrected" command handing those
#: back is the same fault as handing back the key. Conditional rather than
#: unconditional because a mixed request is real -- a production `initiator_id`
#: beside a UAT `secret-key` -- and blanking a value the partner got right
#: sends them to re-check the one thing that was fine.
_SANDBOX_IDENTITY = frozenset({"initiator_id", "user_code"})

#: What a sandbox credential becomes in the corrected command. Not a value --
#: production credentials are per partner and we may not hold this partner's --
#: and not their UAT value either, which is the whole finding.
PRODUCTION_CREDENTIAL = "<your production {field}>"

#: `user_code` is not issued the way the others are: the Guide is explicit that
#: it comes back from Onboard User, per network. "Your production user_code"
#: would send a partner looking through an onboarding mail that never carried
#: one, so the marker names where it actually comes from.
PRODUCTION_USER_CODE = "<the user_code returned by Onboard User on production>"

#: The production signature, in a command that arrived carrying the UAT one.
#: Deliberately not `SIGN_HERE`: a partner holding two Authenticator Keys and
#: signing with the wrong one is exactly how this ticket happens, so the
#: instruction has to say which key.
SIGN_PRODUCTION = "<sign the timestamp below with your PRODUCTION auth key>"

#: What replaces a PID block whose `wadh` is wrong. The block is a signed
#: capture from the device -- we cannot rebuild one, and echoing theirs back
#: would hand them a command that fails for the reason the reply just gave.
RECAPTURE_PID = "<re-capture the PID with the correct wadh>"

#: What replaces a `secret-key-timestamp` that is not milliseconds. There is no
#: correct constant to substitute -- the right value is *now*, and the diagnosis
#: engine deliberately has no clock -- so the command carries the instruction
#: rather than a number that would be wrong by the time they read it.
STAMP_HERE = "<the current time in milliseconds, 13 digits>"

#: What replaces a plaintext Aadhaar in a field documented as ciphertext.
#:
#: Two reasons, and the second is the harder one. The corrected command must not
#: reprint a value we have just called wrong -- the rule this builder is built
#: around. And the value is a **customer's national identity number**: leaving
#: it in place would carry an Aadhaar out of the thread and into a reply, a
#: draft store and an LLM prompt, which is the leak the sibling project found
#: 175 of after nothing had ever looked.
ENCRYPT_HERE = "<the RSA-encrypted, Base64-encoded Aadhaar>"

#: Where a wrong lookup id lands in the corrected command. We do not hold the
#: lookup tables, so there is no id to substitute -- but reprinting the name we
#: just called wrong would hand the partner a "corrected" command that fails
#: for the exact reason the reply gives. Same principle as `STAMP_HERE`.
def _lookup_placeholder(api_name: str) -> str:
    return f"<the numeric id from the {api_name} API>"


def _marker_for_absent(field_name: str, key: str) -> tuple[str, str, str]:
    """What stands in for a required credential we cannot supply, and why.

    Returns ``(marker, placeholder_note, change_note)`` for every field in
    `_CREDENTIAL_LOCATIONS`, so the "supply what is simply absent" pass can
    write one unconditionally instead of carrying a per-field ``if`` that the
    next credential gets left out of.

    The two signature fields keep instructions rather than placeholders: a
    ``secret-key`` is derived per request and a timestamp is a clock reading,
    so "<please supply>" would be the wrong shape of ask. Everything else is a
    value the partner already holds and simply did not paste, so the marker
    names *which* value, in the production wording -- these commands only reach
    this branch on production, where we hold nothing printable.
    """
    if field_name == "secret_key":
        return (
            SIGN_HERE,
            "the secret-key, generated for this request",
            "secret-key added, with a generation instruction",
        )
    if field_name == "secret_key_timestamp":
        return (
            STAMP_HERE,
            "the secret-key-timestamp, in milliseconds",
            "secret-key-timestamp added, with a generation instruction",
        )
    if field_name == "user_code":
        # Not issued like the others -- Onboard User returns it, per network --
        # so "your production user_code" would send them hunting through an
        # onboarding mail that never carried one.
        return (
            PRODUCTION_USER_CODE,
            "your production user_code",
            "user_code added, with a placeholder for your value",
        )
    return (
        PRODUCTION_CREDENTIAL.format(field=key),
        f"your production {key}",
        f"{key} added, with a placeholder for your value",
    )


_URL_RULES = {"URL.HOST", "URL.PORT", "URL.API_VERSION", "URL.MALFORMED"}
#: Where a corrected command may write a credential. Second line of defence:
#: `CredentialSpec.partner_facing` already stops `auth_key` becoming a finding,
#: and a missing entry here stops any future finding from reaching the command.
#: `auth-key` is deliberately absent -- it is not a header of any documented
#: API, and the value behind it is the key a `secret-key` is derived from.
_CREDENTIAL_LOCATIONS = {
    "developer_key": ("header", "developer_key"),
    "secret_key": ("header", "secret-key"),
    "secret_key_timestamp": ("header", "secret-key-timestamp"),
    "user_code": ("body", "user_code"),
    "initiator_id": ("body", "initiator_id"),
}


@dataclass(frozen=True, slots=True)
class CurlPair:
    original: str
    corrected: str | None
    placeholders: tuple[str, ...] = ()
    #: Human-readable list of what the corrected command changed.
    changes: tuple[str, ...] = ()


def render_curl(
    request: NormalizedRequest,
    *,
    verbatim_body: bool = False,
    multipart_files: tuple[str, ...] = (),
) -> str:
    """Render a request as a copy-pasteable cURL command.

    ``verbatim_body`` reproduces the body exactly as the partner wrote it,
    rather than re-serialising the parsed fields. It is used for the *original*
    command: re-serialising sorts the keys and reformats the JSON, so a partner
    reading "this is what you sent" would see something they did not send.
    Header names are still normalised -- their order carries no meaning in HTTP.

    ``multipart_files`` switches the body to ``--form`` parts: one JSON part
    named :data:`MULTIPART_JSON_PART` holding every other field, plus one part
    per file. Passed only for the *corrected* command, and only when the
    endpoint's documentation says ``multipart/form-data`` -- one endpoint of the
    101 does, and it is the AePS activation partners write in about. The old
    single-shape renderer printed ``--data '{...}'`` under a
    ``Content-Type: multipart/form-data`` header: a command that cannot work,
    beside a finding that had correctly named the media type.
    """
    url = request.url or PLACEHOLDER
    method = (request.method or "").upper()
    # No `--request` at all when we never saw one, rather than defaulting to
    # POST. The default put `--request POST` into a command captioned "as the
    # partner sent it" on every ticket whose method we could not read -- a verb
    # they did not write, printed back as their own -- and then into the
    # *corrected* command directly beneath our own numbered instruction to use
    # GET. Omitting it is both honest and runnable: curl with no `-X` and no
    # body sends GET, and with a body sends POST, which is exactly what the
    # unknown case leaves undecided.
    first = f"curl --location --request {method} {_quote(url)}" if method else (
        f"curl --location {_quote(url)}"
    )
    lines = [first]
    for name, value in request.headers:
        if multipart_files and name.lower().replace("_", "-") == "content-type":
            # curl generates this header itself, with the boundary the body is
            # actually split on. The documentation says so in as many words:
            # "let your HTTP client set this header itself ... do not hardcode
            # the value." A hardcoded one without a boundary is unparseable.
            continue
        lines.append(f"--header {_quote(f'{name}: {value}')}")

    # `--form` for the *corrected* command when the documentation says so, and
    # for the *original* whenever the partner's own command used it. The second
    # is not the same test as the first: a JSON body sent to the multipart
    # endpoint is a real ticket -- it is exactly what `HEADER.CONTENT_TYPE`
    # reports there -- and rendering that as `--form` would misquote the request
    # under a heading promising the one they sent.
    if multipart_files or request.body_is_multipart:
        own = dict(request.body)
        file_names = multipart_files or tuple(
            name for name, value in request.body if str(value).startswith("@")
        )
        fields = {k: v for k, v in request.body if k not in file_names}
        if fields:
            payload = json.dumps(fields, ensure_ascii=False, separators=(",", ":"))
            lines.append(
                f"--form {_quote(f'{MULTIPART_JSON_PART}={payload};type=application/json')}"
            )
        for name in file_names:
            # Their own part value where we are quoting them back; the
            # placeholder where we are handing them a command to run, because we
            # do not know the path on their machine.
            sent = str(own.get(name, ""))
            part = sent if (verbatim_body and sent) else _file_placeholder(name)
            lines.append(f"--form {_quote(f'{name}={part}')}")
        return " \\\n".join(lines)

    if _is_form_encoded(request) and request.body and not verbatim_body:
        # One `--data-urlencode` per field, which is how every form-encoded
        # sample in the Integration Guide is written.
        #
        # Without this, accepting form-encoded on production produced a
        # *corrected* command carrying the partner's own
        # `Content-Type: application/x-www-form-urlencoded` above a JSON body
        # -- a command that cannot run, with nothing in the reply saying why.
        # The same failure `render_curl`'s multipart branch above exists to
        # prevent: the media type and the body must be reconstructed together
        # or not at all.
        for name, value in request.body:
            lines.append(f"--data-urlencode {_quote(f'{name}={_scalar(value)}')}")
        return " \\\n".join(lines)

    body = _render_body(request, verbatim=verbatim_body)
    if body is not None:
        lines.append(f"--data {_quote(body)}")
    return " \\\n".join(lines)


def build_pair(context: DiagnosisContext, result: DiagnosisResult) -> CurlPair:
    original = render_curl(context.request, verbatim_body=True)
    if result.has_rule("ENGINE.ENVIRONMENT_SCOPE"):
        return CurlPair(original=original, corrected=None)
    if _nothing_to_correct(context):
        # A ticket that quoted a URL and nothing else. "Corrected request:"
        # followed by a bare URL and one header reads as a command to run, and
        # it would fail -- there is nothing here to correct, only things to ask
        # for, and the ask section does that.
        return CurlPair(original=original, corrected=None)

    corrected, placeholders, changes = _apply_corrections(context, result)
    endpoint = context.endpoint
    files: tuple[str, ...] = ()
    if endpoint is not None and endpoint.is_multipart():
        files = tuple(sorted(p.name for p in endpoint.file_params()))
        if files:
            placeholders.extend(f"{name} (as a file part)" for name in files)
            changes.append("body sent as multipart/form-data, with the documents as file parts")
    if not _names_an_endpoint(corrected.url):
        # A "corrected" command whose URL reaches no endpoint -- a bare base
        # URL, or no URL at all -- cannot be run, and it went out that way on
        # four live replies. Nothing is offered rather than that.
        return CurlPair(original=original, corrected=None)
    rendered = render_curl(corrected, multipart_files=files)
    if rendered == original:
        # E3. A block headed "Corrected request:" that is byte-identical to the
        # one above it asserts we found a fault and fixed it, which is a
        # stronger claim than saying nothing -- and it is the shape a reviewer
        # skims past, because it looks like every correct draft. Nothing was
        # corrected, so nothing is offered.
        return CurlPair(original=original, corrected=None)
    if not changes and not placeholders and not result.has_rule("SERVICE.ADVISORY"):
        # E3 again, and the byte compare above cannot catch this one: the
        # original is rendered from the body *as they wrote it* and the
        # corrected one re-serialised, so a perfectly correct `--data` request
        # never compared equal and got "Corrected request:" with nothing in it
        # changed -- under a reply saying the request matched. What decides is
        # whether we changed anything, not whether two renderings agree.
        #
        # The advisory path is the one exception, deliberately: there the
        # template heads the command "For reference, the request as we expect
        # it" rather than claiming a correction, and a partner whose request is
        # right is waiting on *us* and needs something to compare against
        # (`test_the_reference_command_survives_the_suppressed_corrections`).
        return CurlPair(original=original, corrected=None)
    return CurlPair(
        original=original,
        corrected=rendered,
        placeholders=tuple(placeholders),
        changes=tuple(changes),
    )


def _nothing_to_correct(context: DiagnosisContext) -> bool:
    """Whether we ever saw a real request, as opposed to a URL in a sentence."""
    request = context.request
    return not request.headers and not request.body and not (request.raw_body or "").strip()


def _apply_corrections(
    context: DiagnosisContext, result: DiagnosisResult
) -> tuple[NormalizedRequest, list[str], list[str]]:
    request = context.request
    headers: dict[str, str] = {name: value for name, value in request.headers}
    # A deep copy: `_set_nested` writes into nested objects, and a shallow one
    # shares them with the partner's own request -- the one the original
    # command and the diagnosis fingerprint are read from.
    body: dict[str, Any] = copy.deepcopy(dict(request.body))
    raw_body = request.raw_body
    url = request.url
    method = request.method
    placeholders: list[str] = []
    changes: list[str] = []

    # Unconditional, and before any finding is consulted. The Authenticator Key
    # is not a header of any documented API and it is the key a `secret-key` is
    # derived from, so a corrected command must not carry that header whatever
    # is in it: ours would be handing over the signing key, and theirs would be
    # echoing a disclosure back into the reply, the draft store and the LLM
    # prompt. `AuthKeyExposureRule` already tells a partner to remove it; the
    # command it sits next to now agrees with it.
    for existing in list(headers):
        if existing.strip().lower().replace("_", "-") == "auth-key":
            del headers[existing]
            changes.append("auth-key removed (not a header of this API)")

    confirmed = [i for i in result.issues if i.confidence is Confidence.CONFIRMED]

    # R-04 (`aggregation._cap_conflicted`) drops a CONFIRMED finding to LIKELY
    # when its field carries two values in the thread. That cap is about what
    # the *prose* may assert -- it must not decide whether the corrected command
    # prints back a value we just called wrong.
    #
    # Keyed on `confirmed` alone, the two interacted badly: a thread pasting two
    # `aadhar` values (a first attempt and a screenshot of the retry) capped
    # `PAYLOAD.AADHAAR_ENCRYPTION`, skipped the `ENCRYPT_HERE` substitution, and
    # reprinted a customer's plaintext national identity number into the reply,
    # the draft store and the LLM prompt -- the exact leak that placeholder was
    # added to stop. The same interaction disarmed `STAMP_HERE`, the lookup
    # markers and the PID re-capture.
    #
    # So the payload substitutions below are keyed on this wider list. The
    # credential loop deliberately is **not**: those values are the partner's
    # own, echoed back to the partner, so keeping one carries no disclosure --
    # and `test_a_likely_finding_does_not_silently_rewrite_a_value` pins that an
    # ambiguous credential is explained in words rather than quietly replaced.
    # The line is whose value it is: a customer's Aadhaar is a third party's.
    # `_cap_unproven_environment` (E6) lowers every environment-dependent
    # verdict to UNCONFIRMED when the environment was never established --
    # right for the audit record, and it disarmed the substitutions below
    # exactly as R-04's cap did, leaving the partner's own wrong values in a
    # command headed "Corrected request". Second instance of one interaction:
    # **a confidence cap must never decide what the command prints back.**
    #
    # Safe to include here because `_must_withhold` already refuses to reveal a
    # value for an environment we have not established, so these produce a
    # placeholder rather than a value of ours.
    environment_capped = (
        []
        if context.environment_confirmed
        else [i for i in result.issues if i.confidence is Confidence.UNCONFIRMED]
    )

    withheld = [
        i
        for i in result.issues
        if i.confidence is Confidence.CONFIRMED
        or (i.confidence is Confidence.LIKELY and context.is_ambiguous(i.field_name))
    ]

    # -- URL: rebuild from the environment profile, keeping their endpoint ----
    if any(i.rule_id in _URL_RULES for i in confirmed):
        endpoint_path = context.endpoint_path
        if endpoint_path:
            url = f"{context.profile.base_url()}{endpoint_path}"
            changes.append(f"URL corrected to {url}")
        else:
            url = f"{context.profile.base_url()}/{PLACEHOLDER}"
            placeholders.append("the endpoint path")

    # -- a mangled API segment, from OCR ---------------------------------------
    # G2's most embarrassing output. A screenshot read `/ekoicilc/v3` for
    # `/ekoicici/v3` -- one lookalike glyph -- and this builder copied
    # `request.url` forward, so the corrected command we hand the partner
    # carries a prefix that 404s. On production `URL.API_VERSION` is advisory
    # (`LIKELY`, because v1 and v2 are still served), so the block above never
    # fires and nothing else touches the URL.
    #
    # The signal is that **two layers read one string differently**:
    # `context._endpoint_path` strips any `/<api>/v<n>` prefix without
    # complaint, so the endpoint resolved, while the URL rule compared the
    # prefix literally and did not match. A URL that resolves to a documented
    # endpoint under a prefix this environment does not serve is a
    # transcription fault, not a request a partner could have made.
    #
    # The **version is never touched** -- `v1`/`v3` is one edit apart and both
    # are live in production, so snapping it would destroy the exact advisory
    # `UrlApiVersionRule` exists to give.
    repaired = _repair_api_segment(context, url)
    if repaired is not None:
        url = repaired
        changes.append(f"API path segment corrected to {context.profile.version_prefix}")

    # -- method ---------------------------------------------------------------
    for issue in confirmed:
        if issue.rule_id == "METHOD.MATCH" and issue.expected_value:
            method = issue.expected_value.split(",")[0].strip()
            changes.append(f"HTTP method changed to {method}")

    # -- credentials ----------------------------------------------------------
    for issue in confirmed + environment_capped:
        if issue.category is not IssueCategory.AUTH:
            continue
        location = _CREDENTIAL_LOCATIONS.get(issue.field_name)
        if location is None:
            continue
        expected = context.profile.expected_credential(issue.field_name)
        if expected.is_empty:
            # Nothing to substitute. In production that is the normal case and
            # is deliberate: `expected_credential` cannot reach the Authenticator
            # Key at all, and the Developer Key is verified by fingerprint
            # rather than held. Leaving the partner's own broken value in place
            # would hand them a command that still fails, so a signature gets a
            # visible instruction and everything else a placeholder.
            if issue.field_name == "secret_key":
                _replace_header(headers, "secret-key", SIGN_HERE)
                placeholders.append("the secret-key, generated for this request")
                changes.append("secret-key replaced with a generation instruction")
            elif issue.field_name == "secret_key_timestamp":
                # Also has no stored expected value, and for the same reason as
                # the signature: the right answer is the clock at send time.
                # Leaving their own value here would print, one line under a
                # finding calling it wrong, the very number we objected to.
                _replace_header(headers, "secret-key-timestamp", STAMP_HERE)
                placeholders.append("the secret-key-timestamp, in milliseconds")
                changes.append("secret-key-timestamp replaced with a generation instruction")
            elif issue.provided_value and looks_masked(issue.provided_value):
                # A masked value we cannot substitute -- an unidentified partner,
                # or a Developer Key held only as a fingerprint. Echoing their
                # own redaction back produces a "corrected" command that cannot
                # run, which is the one thing this whole builder exists to avoid.
                where, key = location
                if where == "header":
                    _replace_header(headers, key, PLACEHOLDER)
                else:
                    body[key] = PLACEHOLDER
                placeholders.append(f"your full {issue.field_name}")
                changes.append(f"{issue.field_name} placeholder (yours was masked)")
            elif _must_withhold(context, issue.field_name):
                where, key = location
                if where == "header":
                    _replace_header(headers, key, PLACEHOLDER)
                else:
                    body[key] = PLACEHOLDER
                placeholders.append(f"the correct {issue.field_name}")
                changes.append(f"{issue.field_name} replaced with a placeholder")
            continue
        if _must_withhold(context, issue.field_name):
            value = PLACEHOLDER
            placeholders.append(f"the correct {issue.field_name}")
        else:
            value = expected.reveal()
        where, key = location
        if where == "header":
            _replace_header(headers, key, value)
        else:
            body[key] = value
        changes.append(f"{issue.field_name} corrected")

    # -- lookup ids ------------------------------------------------------------
    lookup_apis = {".".join(path): api for path, api in LOOKUP_ID_FIELDS}
    for issue in withheld:
        if issue.rule_id != "PAYLOAD.LOOKUP_ID":
            continue
        api_name = lookup_apis.get(issue.field_name, "lookup")
        marker = _lookup_placeholder(api_name)
        if _set_nested(body, issue.field_name.split("."), marker):
            placeholders.append(f"{issue.field_name}, from the {api_name} API")
            changes.append(f"{issue.field_name} replaced with a lookup instruction")

    # -- a field the API itself rejected ---------------------------------------
    # It said the value is wrong and we do not know the right one, so the
    # command must not print theirs back underneath a finding calling it wrong.
    for issue in withheld:
        if issue.rule_id != "PAYLOAD.API_REJECTED_FIELD":
            continue
        if issue.field_name in body:
            body[issue.field_name] = PLACEHOLDER
            placeholders.append(f"a {issue.field_name} value the API accepts")
            changes.append(f"{issue.field_name} replaced with a placeholder")

    # -- a plaintext Aadhaar ---------------------------------------------------
    # There is nothing to substitute: encrypting it needs the partner's own
    # plaintext and Eko's public key, and we hold neither. What matters is that
    # the number does not travel any further -- see `ENCRYPT_HERE`.
    for issue in withheld:
        if issue.rule_id != "PAYLOAD.AADHAAR_ENCRYPTION":
            continue
        if issue.field_name in body:
            body[issue.field_name] = ENCRYPT_HERE
            placeholders.append(f"{issue.field_name}, encrypted with the Eko public key")
            changes.append(f"{issue.field_name} replaced with an encryption instruction")

    # -- the PID block ---------------------------------------------------------
    # A wrong `wadh` cannot be corrected in a cURL: the PID block is a signed
    # device capture, so the fix is to re-capture it with the right value. But
    # handing back their broken block beside a finding that says it is broken
    # gives them a command that fails for the reason we just named.
    if any(i.rule_id == "PAYLOAD.WADH" for i in withheld) and "piddata" in body:
        body["piddata"] = RECAPTURE_PID
        placeholders.append("the PID block, re-captured with the correct wadh")
        changes.append("piddata replaced with a re-capture instruction")

    # -- every other value a finding called wrong ------------------------------
    # The blocks above act on a fixed list of rule ids, and everything outside
    # that list reached the command untouched: `PAYLOAD.KNOWN_VALUE` said
    # "Provided: Morpho 1300E3 / Please use: MANTRA" and the corrected command
    # underneath still sent `Morpho 1300E3`; a CONFIRMED wrong Content-Type
    # was reprinted as `text/plain`; an int `client_ref_id` stayed an int under
    # "documented as string". So this pass is keyed on the *finding* -- an
    # INVALID payload or header value -- rather than on a rule somebody
    # remembered, and a rule added later is covered by default.
    #
    # It writes a value only where the finding names one concrete literal (or
    # the TYPE coercion is lossless); anything else -- a type name, "at most 20
    # characters", a list of alternatives -- becomes a marker, because printing
    # a guess in a runnable command is the one thing worse than printing theirs.
    # Credentials never pass through here: the credential loop above owns them,
    # with the disclosure rules this pass does not have.
    for issue in withheld:
        if not _generic_substitution_applies(issue):
            continue
        if issue.category is IssueCategory.HEADER and issue.confidence is not Confidence.CONFIRMED:
            # A LIKELY Content-Type is the *tolerated* verdict -- form-encoded
            # on staging, not proven refused -- born LIKELY rather than capped
            # to it, so switching their media type would be the silent "fix"
            # of an unsure finding this module's first rule forbids.
            continue
        value, placeholder = _corrected_value(issue, headers, body)
        if value is _NO_SPOT:
            continue
        if issue.category is IssueCategory.HEADER:
            _replace_header(headers, issue.field_name, value)
        elif not _set_value(body, issue.field_name, value):
            continue
        if placeholder:
            placeholders.append(placeholder)
            changes.append(f"{issue.field_name} replaced with a placeholder")
        else:
            changes.append(f"{issue.field_name} corrected")

    # -- a value they masked, in a field we cannot fill -----------------------
    # `PAYLOAD.FIELD_SHAPE` reports a redacted value (`XXXXXXXX9012`) as
    # UNCONFIRMED, rightly -- but the command underneath still printed their
    # redaction, which cannot run. Their own value, so nothing is disclosed;
    # the fault is only that "Corrected request:" would fail as given.
    for issue in result.issues:
        if issue.rule_id != "PAYLOAD.FIELD_SHAPE" or issue.status is not ValidationStatus.UNCONFIRMED:
            continue
        current = _get_value(body, issue.field_name)
        if (
            isinstance(current, str)
            and looks_masked(current)
            and _set_value(body, issue.field_name, f"<your full {issue.field_name}>")
        ):
            placeholders.append(f"your full {issue.field_name}")
            changes.append(f"{issue.field_name} placeholder (yours was masked)")

    # -- supply what is simply absent -----------------------------------------
    # Filling in a missing required header is not "changing a partner value" --
    # there is no value to change -- and leaving it out would hand them a
    # corrected command that still fails. The point of this block is that the
    # command below actually runs.
    for issue in result.issues:
        if issue.status not in (ValidationStatus.MISSING, ValidationStatus.UNCONFIRMED):
            continue
        # A masked credential is unconfirmed rather than wrong, so no correction
        # is applied to it -- but leaving the partner's own redaction in the
        # command hands them something that cannot be run. Where the correct
        # value is known, fill it in.
        if issue.status is ValidationStatus.UNCONFIRMED and not _unusable_credential(
            context, issue
        ):
            continue
        if issue.rule_id == "HEADER.CONTENT_TYPE":
            _replace_header(headers, "Content-Type", issue.expected_value or "application/json")
            changes.append("Content-Type added")
        elif issue.category is IssueCategory.AUTH:
            location = _CREDENTIAL_LOCATIONS.get(issue.field_name)
            expected = context.profile.expected_credential(issue.field_name)
            if location is None:
                continue
            if expected.is_empty:
                # A required credential that is simply *absent*, with no value
                # of ours to substitute -- production, where
                # `expected_credential` holds the Developer Key as a fingerprint
                # and cannot reach the Authenticator Key at all.
                #
                # Whatever we cannot supply, the command must still *name*. It
                # is headed "Corrected request", and a partner runs it: a
                # credential the reply has just called missing, missing again
                # from the command underneath, hands them back the exact
                # failure they wrote in about and reads as though we did not
                # notice. There is no value to print, but there is always a
                # marker -- and it goes in unconditionally, per field, rather
                # than for whichever fields somebody remembered.
                #
                # That last part is the bug this shape exists to prevent. The
                # two signature headers were special-cased one at a time and
                # everything without a case fell through a bare `continue`, so
                # a production ticket whose Developer Key never arrived got a
                # corrected cURL with no `developer_key` header at all
                # ("Error in payout api", 2026-09-07). `_marker_for_absent`
                # answers for every entry in `_CREDENTIAL_LOCATIONS`, so a
                # credential added there later cannot be silently dropped.
                where, key = location
                marker, note, change = _marker_for_absent(issue.field_name, key)
                if issue.provided_value and looks_masked(issue.provided_value):
                    # Their redaction, and nothing of ours to put in its place.
                    # A placeholder says "put your real value here"; leaving
                    # `443a5**************8622` says nothing and cannot be run.
                    marker = PLACEHOLDER
                    note = f"your full {issue.field_name}"
                    change = f"{issue.field_name} placeholder (yours was masked)"
                if where == "header":
                    _replace_header(headers, key, marker)
                else:
                    body.setdefault(key, marker)
                placeholders.append(note)
                changes.append(change)
                continue
            if _must_withhold(context, issue.field_name):
                value = PLACEHOLDER
                placeholders.append(f"the correct {issue.field_name}")
            else:
                value = expected.reveal()
            where, key = location
            if where == "header":
                _replace_header(headers, key, value)
            else:
                body.setdefault(key, value)
            changes.append(f"{issue.field_name} added")
        elif issue.rule_id == "PAYLOAD.REQUIRED_FIELD" and issue.field_name != "request_body":
            body.setdefault(issue.field_name, PLACEHOLDER)
            placeholders.append(issue.field_name)
            changes.append(f"{issue.field_name} added to the request body")
        elif issue.rule_id == "PAYLOAD.REQUIRED_QUERY_PARAM":
            body.setdefault(issue.field_name, PLACEHOLDER)
            placeholders.append(issue.field_name)
            changes.append(f"{issue.field_name} added to the query string")
        elif issue.rule_id == "PAYLOAD.CONDITIONAL_FIELD":
            # A field the documentation requires for this operator only. It
            # goes in wherever the endpoint puts its parameters -- `render_curl`
            # moves a GET's fields into the query -- because a corrected
            # command missing the one field the finding is about is the
            # "unrunnable corrected command" fault in its purest form.
            body.setdefault(issue.field_name, PLACEHOLDER)
            placeholders.append(issue.field_name)
            changes.append(f"{issue.field_name} added for this operator")

    # Placed **after** the absent-credential block above, deliberately. That
    # block re-instructs any signature it cannot substitute, so running this
    # first left the generic `SIGN_HERE` in a command whose whole finding is
    # that the partner signed with the wrong environment's key.
    # -- the sandbox credentials, sent to production ---------------------------
    # `AUTH.SANDBOX_CREDENTIAL` names the whole set rather than one field, so it
    # carries no `field_name` the credential loop above can act on -- and this
    # is the one place the standing rule bites hardest. The values are real,
    # correct and ours; they are simply for the other environment. Reprinting
    # them under "Corrected request:" would hand the partner back, verbatim, the
    # command that produced the 403 they wrote in about.
    if any(i.rule_id == "AUTH.SANDBOX_CREDENTIAL" for i in confirmed):
        reference = context.staging_reference
        for field_name, (where, key) in _CREDENTIAL_LOCATIONS.items():
            # Wherever it actually is, not only where it belongs. `user_code`
            # and `initiator_id` are declared body fields and arrive in a header
            # often enough -- `find_credential` searches headers, body *and* the
            # query string for exactly that reason. Replacing only the declared
            # location leaves the UAT value sitting in the other one, in a
            # command headed "Corrected request:".
            spot = _credential_spot(headers, body, field_name, where, key)
            if spot is None:
                continue
            where, key, current = spot
            if field_name in _SANDBOX_IDENTITY:
                if reference is None or not is_sandbox_value(
                    str(current), reference.expected_credential(field_name)
                ):
                    continue
            elif field_name not in _SANDBOX_SECRETS:
                continue

            if field_name == "secret_key":
                # Still generated per request, so it keeps an instruction rather
                # than a value -- narrowed to say *which* key, since holding two
                # Authenticator Keys is how they got here.
                marker = SIGN_PRODUCTION
                # The absent/masked block above may already have asked for a
                # secret-key. Two near-identical lines in one "please substitute"
                # sentence reads as a mistake, so this one replaces it.
                placeholders[:] = [
                    text for text in placeholders if "secret-key" not in text
                ]
                placeholders.append("your production secret-key")
            elif field_name == "secret_key_timestamp":
                # Replaced with the pair, not left behind. The timestamp is a
                # clock reading and their own is not *wrong* -- but it is the
                # one they signed with the UAT key, and printing it beside an
                # instruction to sign afresh reads as "keep this number", which
                # is the one thing that guarantees another 403.
                marker = STAMP_HERE
                placeholders.append("the secret-key-timestamp, in milliseconds")
            elif field_name == "user_code":
                marker = PRODUCTION_USER_CODE
                placeholders.append("your production user_code")
            else:
                marker = PRODUCTION_CREDENTIAL.format(field=key)
                placeholders.append(f"your production {key}")

            if where == "header":
                _replace_header(headers, key, marker)
            else:
                body[key] = marker
        changes.append("UAT credentials replaced with their production counterparts")

    # -- a path placeholder the partner never filled in -----------------------
    # The finding says "substitute the real user_code into the path" and the
    # command underneath it printed `.../agent/{user_code}/...` unchanged,
    # against this builder's own stated contract that the command below runs.
    for issue in confirmed:
        if issue.rule_id != "PAYLOAD.REQUIRED_PATH_PARAM" or not issue.provided_value:
            continue
        marker = f"<the real {issue.field_name}>"
        if url and issue.provided_value in url:
            url = url.replace(issue.provided_value, marker, 1)
            placeholders.append(f"the real {issue.field_name} in the path")
            changes.append(f"{issue.field_name} placeholder marked in the path")

    # -- a placeholder of the partner's own, left in the path -----------------
    # `…/sender/{CUSTOMER_MOBILE}/otp`: their redaction of a customer's number,
    # which the path rule rightly does not call a fault. Printed back as it is,
    # the "corrected" command sends the literal braces.
    if url:
        for segment in re.findall(r"\{([A-Za-z][A-Za-z0-9_ -]*)\}", url.partition("?")[0]):
            marker = f"<the real {segment.strip().lower()}>"
            url = url.replace("{" + segment + "}", marker, 1)
            placeholders.append(f"the real {segment.strip().lower()} in the path")

    # -- H3: the command is checked against the contract, not only the findings
    # Everything above writes a field because a *rule fired* about it. A field
    # no rule happened to report simply never appeared, and on production --
    # where we hold nothing printable -- 12 of 12 measured corrected commands
    # omitted a documented required field. This walks the endpoint's own
    # requirements and gives anything still absent a visible placeholder, so a
    # missed rule degrades to "a placeholder the partner fills in" instead of
    # "a line that silently disappears". Before the query rebuild, so a GET's
    # added parameters land in its URL.
    if context.endpoint is not None:
        _complete_from_contract(context.endpoint, request, headers, body, placeholders, changes)

    # -- the URL carries the query, so corrections have to reach it ----------
    #
    # Two faults in one command, both on the live BBPS ticket. The URL was a
    # bare path (`GET /ekoicici/v1/customer/payment/bbps/bill?…`) so the
    # command could not run at all; and every parameter was **also** written
    # into `--data`, so the corrected `initiator_id` went into a body the API
    # would not read while the wrong one stayed in the query it does. A
    # "corrected" command that sends the value we just called wrong is worse
    # than no command.
    if _carries_a_query(context, url, method):
        url = _rebuild_query(context, url, body)
        # The parameters are in the URL now; a body would duplicate them --
        # and `raw_body` has to go with them. `_render_body` falls through to
        # `request.raw_body` when `body` is empty, so clearing only the dict
        # re-printed the partner's **uncorrected** body underneath the
        # corrected query: one command carrying `?initiator_id=<right>` and
        # `--data '{"initiator_id": "<wrong>"}'`, which is verbatim the failure
        # this block exists to prevent.
        body = {}
        raw_body = None

    # -- a host-less URL, completed ---------------------------------------------
    # This lived inside the query branch above, so only a GET was ever
    # completed: a POST pasted as `/ekoapi/v3/tools/kyc/vehicle-rc` came back
    # under "Corrected request:" with no host at all -- a command that cannot
    # run, which is the one thing this builder exists to prevent. Still gated
    # on a confirmed environment inside `_with_base_url`: a guessed host in a
    # runnable command is the advice the drafter withholds everywhere else.
    if _needs_a_base_url(context, url):
        rebuilt = _with_base_url(context, url)
        if rebuilt is not None:
            changes.append(f"URL completed with the {context.profile.name} base URL")
            url = rebuilt

    # -- an endpoint we identified, missing from their URL ---------------------
    # The partner's URL was the bare base (`https://api.eko.in:25002/ekoicici`)
    # and the endpoint came from the text ("Endpoint currently being called:
    # /v3/tools/kyc/vehicle-rc"). Nothing above touched the URL, so the command
    # headed "Corrected request:" went out twice with **no endpoint path** --
    # a call that cannot reach any API. The documented path is the one the
    # reply is about, so it is the one the command carries; its `{param}`
    # segments are marked rather than printed as literals.
    if (
        context.endpoint is not None
        and context.environment_confirmed
        and not _names_an_endpoint(url)
    ):
        path = context.endpoint.path
        for name in context.endpoint.path_template_params():
            path = path.replace("{" + name + "}", f"<the real {name}>")
            placeholders.append(f"the real {name} in the path")
        _base, _, query = (url or "").partition("?")
        url = f"{context.profile.base_url()}{path}" + (f"?{query}" if query else "")
        changes.append(f"URL completed with the documented path of {context.endpoint.name}")

    # -- a production signature is never reprinted -----------------------------
    # A secret-key is single-use: it signs one timestamp, and the timestamp is
    # the clock at send time. The credential loop above replaces the pair only
    # when a finding called it wrong, so a signature we had *verified* was
    # copied into the corrected command with its old timestamp -- a command
    # that fails as stale the moment it is run, sent to two production partners
    # (payout, 2026-09-10; Daily KYC, 2026-09-16). Staging keeps its values:
    # there they are fixed published constants.
    if context.environment.is_production:
        for header, marker, note in (
            ("secret-key", SIGN_HERE, "the secret-key, generated for this request"),
            (
                "secret-key-timestamp",
                STAMP_HERE,
                "the secret-key-timestamp, in milliseconds",
            ),
        ):
            current = _header_value(headers, header)
            if current is None or current.startswith("<"):
                continue
            _replace_header(headers, header, marker)
            if note not in placeholders:
                placeholders.append(note)
            changes.append(f"{header} replaced with a generation instruction")

    corrected = NormalizedRequest.build(
        url=url,
        method=method,
        headers=headers,
        body=body,
        raw_body=raw_body,
        evidence=request.evidence,
    )
    return corrected, placeholders, changes


#: Required headers a contract pass must never add. `auth-key` is the key a
#: signature is derived from and is not a header of any documented API.
_NEVER_ADDED_HEADERS = frozenset({"auth-key"})

#: What an absent signing header gets instead of the generic placeholder: the
#: same instructions the credential blocks use, so one command never asks for
#: the same thing two ways.
_HEADER_MARKERS = {"secret-key": SIGN_HERE, "secret-key-timestamp": STAMP_HERE}


def _complete_from_contract(
    endpoint,
    request: NormalizedRequest,
    headers: dict[str, str],
    body: dict[str, Any],
    placeholders: list[str],
    changes: list[str],
) -> None:
    """Add a placeholder for every documented requirement still absent (H3).

    Three hazards, each closed here rather than by the caller remembering:

    * **only adds.** `setdefault` for the body and an absent-only check for
      headers -- a corrected command never changes a value we did not call
      wrong (the standing rule Q5 closed on);
    * **no `content-type` on a multipart endpoint.** curl writes its own
      boundary, which is why `ContentTypeRule` never asks for one there;
    * **an unknown endpoint is never completed.** The caller passes only a
      resolved one: guessing a header set for a path in no bundle entry is how a
      wrong "correction" reaches a partner.

    File parameters are left to the multipart rendering, which turns each into
    its own `--form` part; path parameters live in the URL, which the blocks
    above already mark.
    """
    for header in endpoint.required_headers():
        name = header.name.lower().replace("_", "-")
        if name in _NEVER_ADDED_HEADERS:
            continue
        if name == "content-type" and endpoint.is_multipart():
            continue
        if _header_value(headers, header.name) is not None:
            continue
        headers[header.name] = _HEADER_MARKERS.get(name, PLACEHOLDER)
        placeholders.append(header.name)
        changes.append(f"{header.name} added (required by the documentation)")

    for param in endpoint.required_params():
        if param.location == "path" or param.type_name == "file":
            continue
        if param.name in body or request.field_anywhere(param.name) is not None:
            continue
        if any(key.startswith((f"{param.name}_", f"{param.name}.")) for key in body):
            # Sent as separate parts (`office_address_city`, ...). The finding
            # says so and leaves the shape to the partner; a placeholder here
            # would contradict it by calling the object absent.
            continue
        if param.name in request.withheld_body:
            # Present with its value hidden -- the partner chose not to paste
            # it, and `PAYLOAD.REQUIRED_FIELD` already declines to call that
            # absent. Adding it here would print a placeholder over a field
            # they did send.
            continue
        body[param.name] = PLACEHOLDER
        placeholders.append(param.name)
        changes.append(f"{param.name} added (required by the documentation)")


#: Rules whose value a dedicated block in `_apply_corrections` already replaces,
#: each with its own instruction. `PAYLOAD.UNDOCUMENTED_FIELD` is here because
#: its finding is about the field's *name*: blanking its value would answer a
#: question the finding never asked.
_SUBSTITUTED_ELSEWHERE = frozenset(
    {
        "PAYLOAD.LOOKUP_ID",
        "PAYLOAD.API_REJECTED_FIELD",
        "PAYLOAD.AADHAAR_ENCRYPTION",
        "PAYLOAD.WADH",
        "PAYLOAD.UNDOCUMENTED_FIELD",
        "PAYLOAD.REQUIRED_PATH_PARAM",
    }
)

#: Rules whose `expected_value` is, by construction, the value itself: a media
#: type, or the accepted values off `config/endpoint_field_values.json`. Every
#: other rule's is a description -- `string`, `at most 20 characters` -- and
#: pasting it into a runnable command as though it were a value is invention.
_LITERAL_EXPECTED = frozenset({"PAYLOAD.KNOWN_VALUE", "HEADER.CONTENT_TYPE"})

#: "This request carries no such field" -- distinct from a field whose value is
#: ``None``.
_NO_SPOT: Any = object()


def _generic_substitution_applies(issue) -> bool:
    return (
        issue.status is ValidationStatus.INVALID
        and issue.category in (IssueCategory.PAYLOAD, IssueCategory.HEADER)
        and issue.rule_id not in _SUBSTITUTED_ELSEWHERE
        and not _is_credential_name(issue.field_name)
    )


def _is_credential_name(name: str) -> bool:
    """Whether ``name`` is any spelling of a credential, in a header or a body."""
    target = name.strip().lower().replace("-", "_")
    if target in _CREDENTIAL_LOCATIONS or target == "auth_key":
        return True
    return any(
        candidate.lower().replace("-", "_") == target
        for spec in CREDENTIALS
        for candidate in (spec.canonical, *spec.header_names, *spec.body_names)
    )


def _corrected_value(
    issue, headers: dict[str, str], body: dict[str, Any]
) -> tuple[Any, str | None]:
    """``(value, placeholder_note)`` for an INVALID finding, or ``_NO_SPOT``.

    ``placeholder_note`` is ``None`` when ``value`` is a real value the
    partner can run as it stands.
    """
    name = issue.field_name
    if issue.category is IssueCategory.HEADER:
        current = _header_value(headers, name)
    else:
        current = _get_value(body, name)
    if current is _NO_SPOT or current is None:
        # Never invented: a field they did not send is a *missing* finding,
        # and the absent-field pass below owns those.
        return _NO_SPOT, None
    expected = (issue.expected_value or "").strip()
    if issue.rule_id == "PAYLOAD.TYPE":
        coerced = _coerce(current, expected)
        if coerced is not _NO_SPOT:
            return coerced, None
        kind = expected or "documented type"
        article = "an" if kind[:1].lower() in "aeiou" else "a"
        return f"<{name} as {article} {kind}>", f"{name}, as {article} {kind}"
    if issue.rule_id in _LITERAL_EXPECTED and expected:
        if ", " not in expected:
            return expected, None
        # A list of accepted values. Picking one would be a guess about which
        # the partner meant; they choose.
        return f"<one of: {expected}>", f"{name}, one of {expected}"
    if expected:
        return f"<{name}, {expected}>", f"a {name} value that is {expected}"
    return f"<a valid {name}>", f"a valid {name}"


#: An integer spelled the way `json` would spell it -- no leading zero, so
#: `"007"` is never turned into `7`, which would lose what they sent.
_INTEGER_TEXT = re.compile(r"-?(?:0|[1-9]\d*)")


def _coerce(value: Any, type_name: str) -> Any:
    """``value`` as ``type_name``, where that loses nothing; else ``_NO_SPOT``.

    `12345` -> `"12345"` is the same value in the documented type, so the
    command can carry it. `"12.50"` -> `12.5` is not (the trailing zero was
    theirs), and neither is `"True"` -> `true`, so those become a marker.
    """
    if type_name == "string":
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return str(value)
        return _NO_SPOT
    if not isinstance(value, str):
        return _NO_SPOT
    if type_name in ("integer", "number") and _INTEGER_TEXT.fullmatch(value):
        return int(value)
    if type_name == "number":
        try:
            number = float(value)
        except ValueError:
            return _NO_SPOT
        # `nan`/`inf` round-trip through repr and are not JSON at all.
        lossless = math.isfinite(number) and repr(number) == value
        return number if lossless else _NO_SPOT
    if type_name == "boolean" and value in ("true", "false"):
        return value == "true"
    if type_name in ("object", "array"):
        try:
            parsed = json.loads(value)
        except ValueError:
            return _NO_SPOT
        wanted = dict if type_name == "object" else list
        return parsed if isinstance(parsed, wanted) else _NO_SPOT
    return _NO_SPOT


def _get_value(body: dict[str, Any], name: str) -> Any:
    if name in body:
        return body[name]
    current: Any = body
    for key in name.split("."):
        if not isinstance(current, dict) or key not in current:
            return _NO_SPOT
        current = current[key]
    return current


def _set_value(body: dict[str, Any], name: str, value: Any) -> bool:
    if name in body:
        body[name] = value
        return True
    return "." in name and _set_nested(body, name.split("."), value)


def _set_nested(body: dict[str, Any], path: list[str], value: Any) -> bool:
    """Write ``value`` at ``path``, only if every level already exists.

    Never creates a level: a nested object the partner did not send is a
    *missing field* finding, and inventing `{"state_id": ...}` around it would
    put a half-built object into a command presented as runnable.
    """
    current: Any = body
    for key in path[:-1]:
        if not isinstance(current, dict) or key not in current:
            return False
        current = current[key]
    if not isinstance(current, dict) or path[-1] not in current:
        return False
    current[path[-1]] = value
    return True


def _carries_a_query(context: DiagnosisContext, url: str | None, method: str | None) -> bool:
    """Whether this endpoint's parameters belong in the URL rather than a body.

    Documentation first: an endpoint whose parameters are declared `in: query`
    takes them in the query string whatever the verb. A `GET` whose URL already
    has a query string is the fallback for an endpoint we could not resolve.
    """
    endpoint = context.endpoint
    if endpoint is not None and endpoint.params_in("query"):
        return True
    return bool(url) and "?" in (url or "") and (method or "").upper() == "GET"


def _rebuild_query(context: DiagnosisContext, url: str | None, body: dict[str, Any]) -> str | None:
    """Write the corrected parameters back into the URL's query string.

    Order is the partner's own where they sent a parameter, then anything added,
    alphabetically -- so the command is stable and reads like theirs.
    """
    if not url:
        return url
    base, _, existing = url.partition("?")
    # Every parameter the partner sent survives, with the corrected value where
    # we have one. Keeping only the keys that appeared in `body` dropped any
    # query parameter fusion produced no candidate for -- so the "corrected"
    # command sent *fewer* parameters than the original. A repeated key
    # (`?a=1&a=2`) collapses to its last value rather than being emitted twice.
    merged: dict[str, str] = {}
    ordered: list[str] = []
    for key, value in urllib.parse.parse_qsl(existing, keep_blank_values=True):
        if key not in merged:
            ordered.append(key)
        merged[key] = _scalar(body[key]) if key in body else value
    for key in sorted(body):
        if key not in merged:
            ordered.append(key)
            merged[key] = _scalar(body[key])
    if not ordered:
        return url
    # `quote`, not the default `quote_plus`: a placeholder is text a human
    # replaces, and `<please+supply>` reads as a value rather than a gap. The
    # whole URL is single-quoted in the command, so a literal space is safe.
    query = urllib.parse.urlencode(
        [(key, merged[key]) for key in ordered],
        safe="<> ,",
        quote_via=urllib.parse.quote,
    )
    return f"{base}?{query}"


#: A leading ``/<api>/v<n>`` prefix, captured in three parts so the API segment
#: can be replaced while the version is left exactly as written.
_API_PREFIX = re.compile(r"^/([A-Za-z][A-Za-z0-9_-]*)(/v\d+)(?=/|$)", re.IGNORECASE)

#: Everything after the authority in an absolute URL.
_AUTHORITY = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]*://[^/]*")


def _repair_api_segment(context: DiagnosisContext, url: str | None) -> str | None:
    """``url`` with its API segment snapped to the profile's, or ``None``.

    ``None`` for "nothing to do", which is every ordinary request: a partner on
    the right prefix, a URL with no ``/<api>/v<n>`` prefix at all, or an
    endpoint we could not resolve.

    Three gates, and each one is what keeps this from rewriting a URL a partner
    really sent:

    * the endpoint must have **resolved from the URL** -- `endpoint_from_text`
      means the endpoint came from a heading beside a console screenshot, so
      the URL may be a proxy of ours and its first segment is not evidence of
      anything;
    * the path must carry a version prefix in the documented shape;
    * only the API segment is compared, and only the API segment is replaced.
    """
    if not url or context.endpoint_from_text or not context.endpoint_path:
        return None
    expected = _API_PREFIX.match(context.profile.version_prefix)
    if expected is None:
        return None
    authority = _AUTHORITY.match(url)
    head = authority.group(0) if authority else ""
    path = url[len(head) :]
    found = _API_PREFIX.match(path)
    if found is None or found.group(1).lower() == expected.group(1).lower():
        return None
    return f"{head}/{expected.group(1)}{found.group(2)}{path[found.end() :]}"


def _unusable_credential(context: DiagnosisContext, issue) -> bool:
    """Whether this unconfirmed credential cannot be run as it stands.

    Two shapes, and the second was found by reading a drafted body rather than a
    test. A **masked** value is the long-standing one: the partner's own
    redaction in a command headed "Corrected request" hands them something that
    cannot run.

    An **OCR-only** value is the same failure through a different door. The
    credential rules now abstain on a misread rather than accusing at
    CONFIRMED (G3) -- which is right -- but abstaining moved the finding out of
    `withheld`, so the substitution stopped happening and the command carried
    the misread key: `aaaabbbbccccddddeeeeffff0000111`, 31 characters, under a
    finding that had just said we could not check it. A partner running that
    gets back the exact error they wrote in about.

    Deliberately not gated on the shape as well, unlike the abstention itself.
    Here the question is not "is this a misread?" but "can this command run?",
    and a value we read out of a picture is not one to print in a command
    either way.
    """
    return bool(
        issue.category is IssueCategory.AUTH
        and issue.provided_value
        and (
            looks_masked(issue.provided_value)
            or context.is_ocr_only(issue.field_name)
        )
    )


def _names_an_endpoint(url: str | None) -> bool:
    """Whether ``url`` carries a path past the base URL's `/<api>/v<n>` prefix."""
    if not url or url.startswith("<"):
        return False
    if "://" in url:
        path = urllib.parse.urlsplit(url).path
    else:
        path = url.partition("?")[0]
    prefixed = _API_PREFIX.match(path)
    if prefixed:
        path = path[prefixed.end() :]
    elif re.fullmatch(r"/?[A-Za-z][A-Za-z0-9_-]*/?", path):
        # `/ekoicici` alone: the API segment with no version and nothing after it.
        return False
    return bool(path.strip("/"))


def _needs_a_base_url(context: DiagnosisContext, url: str | None) -> bool:
    return bool(url) and (url or "").startswith("/")


def _with_base_url(context: DiagnosisContext, url: str | None) -> str | None:
    """A rooted path completed into a runnable URL, or ``None``.

    Only where the environment is confirmed. With it unknown the base URL is a
    guess, and a guessed host in a command presented as runnable is the same
    wrong advice the drafter withholds everywhere else.
    """
    if not context.environment_confirmed or not url:
        return None
    if context.endpoint_from_text:
        # `endpoint_path` is then the *documented template*, not their path:
        # completing with it would print `{user_code}` into the command, or a
        # different endpoint from the one their URL names.
        return None
    path = context.endpoint_path
    if not path:
        return None
    base, _, query = (url or "").partition("?")
    prefixed = _API_PREFIX.match(base)
    root = context.profile.base_url().removesuffix(context.profile.version_prefix)
    if prefixed and root != context.profile.base_url():
        # Their own `/<api>/v<n>` prefix is kept, and only the scheme, host and
        # port are added. Swapping in the profile's prefix rewrote `/v1` to
        # `/v3` on production, where v1 is still served and `URL.API_VERSION`
        # is advice in words (LIKELY) -- a value changed silently, against
        # this module's first rule. A wrong API *segment* was already snapped
        # by `_repair_api_segment`, and a CONFIRMED URL finding rebuilds the
        # whole URL before this is reached.
        completed = f"{root}{base}"
    else:
        completed = f"{context.profile.base_url()}{path}"
    return f"{completed}?{query}" if query else completed


def _is_sensitive(field_name: str) -> bool:
    return field_name in {"developer_key", "secret_key", "auth_key"}


def _must_withhold(context: DiagnosisContext, field_name: str) -> bool:
    """Mirror the credential rule: an unconfirmed environment withholds every
    value, the sharing policy withholds only the sensitive ones."""
    if not context.environment_confirmed:
        return True
    return _is_sensitive(field_name) and not context.may_share_secrets()


def _credential_spot(
    headers: dict[str, str],
    body: dict[str, Any],
    field_name: str,
    default_where: str,
    default_key: str,
) -> tuple[str, str, str] | None:
    """Where this credential actually sits in the request, and its value.

    Returns ``(where, key, value)``, preferring the header spellings the
    catalogue declares and falling back to the body ones -- the same order
    :func:`app.config.environments.find_credential` searches in, so the builder
    and the rules cannot disagree about which of two copies is "the" value.
    """
    spec = credential_spec(field_name)
    header_names = spec.header_names if spec else ()
    body_names = spec.body_names if spec else ()
    for name in header_names or ((default_key,) if default_where == "header" else ()):
        value = _header_value(headers, name)
        if value is not None:
            return "header", name, value
    for name in body_names or ((default_key,) if default_where == "body" else ()):
        if name in body:
            return "body", name, str(body[name])
    return None


def _header_value(headers: dict[str, str], name: str) -> str | None:
    """This header's value, whatever spelling the request used for the name."""
    target = name.lower().replace("_", "-")
    for key, value in headers.items():
        if key.lower().replace("_", "-") == target:
            return value
    return None


def _replace_header(headers: dict[str, str], name: str, value: str) -> None:
    """Replace case-insensitively, keeping the first spelling they used.

    **Every** match, not the first: two spellings of one header (`Content-Type`
    and `content-type`) used to leave the second holding the value we had just
    called wrong, in the same command as the corrected one. The duplicates are
    dropped, so the command sends the header once.
    """
    target = name.lower().replace("_", "-")
    matches = [key for key in headers if key.lower().replace("_", "-") == target]
    if not matches:
        headers[name] = value
        return
    headers[matches[0]] = value
    for duplicate in matches[1:]:
        del headers[duplicate]


def _is_form_encoded(request: NormalizedRequest) -> bool:
    """Whether this request's own Content-Type says form-encoded.

    Read off the request rather than the endpoint: production accepts either,
    so the partner's choice is the one to reproduce -- the corrected command
    must not silently switch them to the other notation.
    """
    provided = request.header("content-type")
    if not provided:
        return False
    return provided.split(";")[0].strip().lower() == FORM_ENCODED


def _scalar(value: object) -> str:
    """A body value as a form field. Nested objects are JSON, as the API takes
    them -- `office_address` really is a JSON object inside a form field."""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _render_body(request: NormalizedRequest, *, verbatim: bool = False) -> str | None:
    if verbatim and request.raw_body:
        return request.raw_body
    fields = dict(request.body)
    if verbatim and not request.raw_body:
        # `body` is reconstructed evidence, not something the partner typed:
        # the extractor puts every query-string parameter into it so the
        # credential rules can find an `initiator_id` that lives in a URL. In
        # the *original* command that reconstruction became a `--data` block
        # the partner never sent -- on a BBPS GET, all eight query parameters
        # were printed back a second time as a JSON body, under the caption
        # "as the partner sent it".
        #
        # Only a value the URL already carries is dropped. A field described in
        # prose ("we send user_code 12345") has no other home in the command
        # and is still shown.
        in_url = request.query_params()
        fields = {
            name: value
            for name, value in fields.items()
            if str(in_url.get(name, object())) != str(value)
        }
    if fields:
        return json.dumps(fields, indent=2, ensure_ascii=False)
    return request.raw_body


def _quote(value: str) -> str:
    """Single-quote for the shell, escaping any embedded single quote."""
    return "'" + value.replace("'", "'\\''") + "'"
