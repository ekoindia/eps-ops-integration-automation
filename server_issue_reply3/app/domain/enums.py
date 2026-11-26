"""Vocabulary shared by every layer.

The five-state :class:`ValidationStatus` is deliberate: a boolean cannot
distinguish "wrong" from "not provided" from "cannot determine", and conflating
those is how a diagnosis ends up telling a partner that a field they never sent
is correct.
"""

from __future__ import annotations

from enum import StrEnum


class ValidationStatus(StrEnum):
    VALID = "VALID"
    INVALID = "INVALID"
    MISSING = "MISSING"
    UNCONFIRMED = "UNCONFIRMED"
    NOT_APPLICABLE = "NOT_APPLICABLE"


class DetectedEnvironment(StrEnum):
    """Which environment a partner's request is actually against.

    Detected from the evidence, not assumed from the mailbox: one support inbox
    receives both staging and production tickets.
    """

    STAGING = "STAGING"
    PRODUCTION = "PRODUCTION"
    UNKNOWN = "UNKNOWN"


class Confidence(StrEnum):
    CONFIRMED = "CONFIRMED"
    LIKELY = "LIKELY"
    UNCONFIRMED = "UNCONFIRMED"


class IssueCategory(StrEnum):
    #: Production only: which partner is this, and could we establish it?
    #: Nothing about a per-partner credential means anything until this is
    #: settled, so it sorts ahead of everything else.
    PARTNER = "PARTNER"
    URL = "URL"
    ENDPOINT = "ENDPOINT"
    METHOD = "METHOD"
    AUTH = "AUTH"
    HEADER = "HEADER"
    PAYLOAD = "PAYLOAD"
    RESPONSE = "RESPONSE"
    #: The request was well-formed and correct for the call made -- but the
    #: documentation says a different call had to succeed first. Its own
    #: category because nothing in the request is wrong: the fix is another
    #: request, not a change to this one.
    SEQUENCE = "SEQUENCE"
    #: Production only: the request was well-formed and the platform refused it
    #: anyway -- an IP that is not on the account's allowlist.
    ACCESS = "ACCESS"
    SERVICE = "SERVICE"
    ENGINE = "ENGINE"


class RuleAuthority(StrEnum):
    """Where a rule's expected value comes from -- so a finding can say so.

    `PRODUCTION_DIAGNOSIS_CASES.md` documents this vocabulary as the difference
    between a fact and an assumption.

    **`GUIDE` was removed on 2026-09-21**, when the MCP bundle became the only
    source of truth and `docs/API_Integration_Guide.txt` was deleted. The facts
    it labelled -- the production port, the `wadh` constant, the nine
    transcribed status codes -- are still true and still stated; they are
    `BUSINESS_RULE` now, which is what "true in production and not on a page we
    can link" has always meant. Nothing about a *verdict* changed.
    """

    #: Published EPS documentation -- a page a partner can be linked to.
    DOCUMENTATION = "DOCUMENTATION"
    #: Reproduced from `server_creds_share`, which runs in production today:
    #: a live `ekocsp` lookup, or a fingerprint against its provisioning ledger.
    VERIFIED = "VERIFIED"
    #: True in production and written down nowhere.
    BUSINESS_RULE = "BUSINESS_RULE"
    #: A value this deployment was configured with.
    CONFIGURATION = "CONFIGURATION"
    #: Nothing settles it. **No rule stamps this, by design** -- an unresolved
    #: expectation is reported as needing a human and never becomes a verdict.
    #: The member exists so the taxonomy is complete where documentation and
    #: configuration are described, not so a finding can claim it.
    UNRESOLVED = "UNRESOLVED"


class EvidenceSource(StrEnum):
    EMAIL_BODY = "EMAIL_BODY"
    ATTACHMENT_TEXT = "ATTACHMENT_TEXT"
    ATTACHMENT_OCR = "ATTACHMENT_OCR"
    NOT_PROVIDED = "NOT_PROVIDED"
    #: A response **we** received by calling the API ourselves -- never
    #: something the partner sent. Ranked below every partner source, so it can
    #: never displace what the partner actually reported.
    AUTOMATED_TEST = "AUTOMATED_TEST"


class BillingClass(StrEnum):
    """Whether a call to an endpoint debits the partner, per the billing map.

    ``UNKNOWN`` is what anything not explicitly ``FREE`` becomes -- a typo, a
    missing entry, an unreviewed one. It is never executed.
    """

    FREE = "FREE"
    CHARGED = "CHARGED"
    UNKNOWN = "UNKNOWN"


class SideEffect(StrEnum):
    """What a call changes in the world, **reviewed by hand** per endpoint.

    Separate from billing on purpose: a FREE refund still moves money, and a
    FREE send-OTP still texts a real customer. Only ``NONE`` is executable.
    """

    NONE = "NONE"
    STATE_CHANGE = "STATE_CHANGE"
    EXTERNAL_MESSAGE = "EXTERNAL_MESSAGE"
    MONEY = "MONEY"
    UNKNOWN = "UNKNOWN"


class TransportClass(StrEnum):
    """What came back from a call we made, before any business meaning."""

    #: A JSON object carrying the EPS envelope (`status` or `response_type_id`).
    RESPONDED = "RESPONDED"
    #: JSON, but not the documented envelope.
    UNEXPECTED_SHAPE = "UNEXPECTED_SHAPE"
    NOT_JSON = "NOT_JSON"
    EMPTY = "EMPTY"
    TRUNCATED = "TRUNCATED"
    HTTP_ERROR = "HTTP_ERROR"
    #: 401/403. Kept apart from other HTTP errors because our own credentials or
    #: an IP allowlist can cause it -- it is never evidence about the partner.
    HTTP_AUTH_REFUSED = "HTTP_AUTH_REFUSED"
    #: The envelope says the upstream is failing ("technical difficulties").
    UPSTREAM_DEGRADED = "UPSTREAM_DEGRADED"
    TIMEOUT = "TIMEOUT"
    TLS_ERROR = "TLS_ERROR"
    NETWORK_ERROR = "NETWORK_ERROR"
    #: The transport refused to send it at all (host not the profile's,
    #: a redirect). Defence in depth behind the gate.
    REFUSED = "REFUSED"
    #: A claim with no completion -- a run died mid-call. Never re-executed.
    INCONCLUSIVE = "INCONCLUSIVE"


class ProbeVerdict(StrEnum):
    """What our own call says about the ticket, decided in `app/diagnosis/`."""

    #: `status == 0` and the documented success `response_type_id`.
    SUCCESS = "SUCCESS"
    #: A failure code this endpoint (or the global table) documents.
    DOCUMENTED_FAILURE = "DOCUMENTED_FAILURE"
    #: An envelope we cannot place. No claim is made from it.
    UNDOCUMENTED = "UNDOCUMENTED"
    #: The call itself failed, or failed on our side. No claim either.
    INCONCLUSIVE = "INCONCLUSIVE"
    #: The call was not made.
    NOT_EXECUTED = "NOT_EXECUTED"


class IssueCode(StrEnum):
    PARTNER_NOT_IDENTIFIED = "PARTNER_NOT_IDENTIFIED"
    PARTNER_NOT_FOUND = "PARTNER_NOT_FOUND"
    MULTIPLE_PARTNERS_MATCHED = "MULTIPLE_PARTNERS_MATCHED"
    #: The `secret-key` header carried the Authenticator Key itself. Its own
    #: code because the useful reply -- "that value is the input to the
    #: signature, not the signature" -- is nothing like "signature mismatch".
    SECRET_KEY_IS_AUTH_KEY = "SECRET_KEY_IS_AUTH_KEY"
    SECRET_KEY_NOT_DERIVED = "SECRET_KEY_NOT_DERIVED"
    SECRET_KEY_MALFORMED = "SECRET_KEY_MALFORMED"
    TIMESTAMP_MALFORMED = "TIMESTAMP_MALFORMED"
    #: Digit-shaped, but not milliseconds -- a seconds epoch is the common
    #: case and it is a different fault from a stale clock.
    TIMESTAMP_WRONG_UNIT = "TIMESTAMP_WRONG_UNIT"
    TIMESTAMP_STALE = "TIMESTAMP_STALE"
    #: Proven past the two-minute window: the server's own response ``Date``
    #: shows the request arrived more than `eps.SIGNATURE_VALIDITY_MS` after its
    #: timestamp. Distinct from `TIMESTAMP_STALE`, which is measured against the
    #: email and is only ever a suspicion; this one is measured against the
    #: server's clock, so it is a fact about the call.
    TIMESTAMP_EXPIRED = "TIMESTAMP_EXPIRED"
    #: Freshness could not be measured at all, because nothing in the thread
    #: gave a time to anchor it to. Distinct from `TIMESTAMP_STALE`: one says
    #: the clock looks wrong, this says we never looked. It used to be silence.
    TIMESTAMP_FRESHNESS_UNMEASURED = "TIMESTAMP_FRESHNESS_UNMEASURED"
    #: The signing key is travelling in a request header. Never fatal to the
    #: call, always worth telling them.
    AUTH_KEY_EXPOSED = "AUTH_KEY_EXPOSED"
    IP_NOT_WHITELISTED = "IP_NOT_WHITELISTED"
    #: The PID block's wadh attribute is absent or not the documented one.
    WRONG_WADH = "WRONG_WADH"
    NO_URL = "NO_URL"
    MALFORMED_URL = "MALFORMED_URL"
    #: A rooted path was stated but no host beside it. Distinct from NO_URL
    #: (they told us nothing) and from MALFORMED_URL (what they told us is
    #: broken): the path is usable and may even settle the environment, and
    #: only the host is absent.
    HOST_NOT_STATED = "HOST_NOT_STATED"
    WRONG_HOST = "WRONG_HOST"
    WRONG_PORT = "WRONG_PORT"
    WRONG_API_VERSION = "WRONG_API_VERSION"
    ENDPOINT_UNCONFIRMED = "ENDPOINT_UNCONFIRMED"
    WRONG_HTTP_METHOD = "WRONG_HTTP_METHOD"
    METHOD_UNCONFIRMED = "METHOD_UNCONFIRMED"
    WRONG_USER_CODE = "WRONG_USER_CODE"
    WRONG_INITIATOR_ID = "WRONG_INITIATOR_ID"
    WRONG_DEVELOPER_KEY = "WRONG_DEVELOPER_KEY"
    #: The credentials are ours and they are real -- they are just the sandbox
    #: set, sent to production. Its own code because the useful reply is nothing
    #: like "this key is wrong": the partner has a correct, working credential
    #: set and is pointing it at the wrong environment, and the fix is to ask
    #: for (or use) the production one rather than to re-check what they typed.
    SANDBOX_CREDENTIAL_IN_PRODUCTION = "SANDBOX_CREDENTIAL_IN_PRODUCTION"
    WRONG_SECRET_KEY = "WRONG_SECRET_KEY"
    WRONG_SECRET_KEY_TIMESTAMP = "WRONG_SECRET_KEY_TIMESTAMP"
    WRONG_AUTH_KEY = "WRONG_AUTH_KEY"
    MISSING_CREDENTIAL = "MISSING_CREDENTIAL"
    #: We hold no expected value for this credential, so it was not compared.
    #: An **operator** fact about this deployment, never a partner fault:
    #: it reaches the run log and staff notices, and the drafter strips it
    #: from every partner-facing reply (I5).
    CREDENTIAL_NOT_CONFIGURED = "CREDENTIAL_NOT_CONFIGURED"
    MISSING_HEADER = "MISSING_HEADER"
    WRONG_CONTENT_TYPE = "WRONG_CONTENT_TYPE"
    MISSING_REQUIRED_FIELD = "MISSING_REQUIRED_FIELD"
    #: A documented **query** or **path** parameter the request never carried.
    #: Its own code because the fix differs from a body field: one goes in the
    #: query string, one is substituted into the path.
    MISSING_REQUIRED_PARAM = "MISSING_REQUIRED_PARAM"
    #: A field the snapshot does not document. `LIKELY` only -- the published
    #: bundle is demonstrably incomplete, so this is a statement about our
    #: documentation rather than about the request.
    UNDOCUMENTED_FIELD = "UNDOCUMENTED_FIELD"
    #: A field whose value is an id from a lookup API carried a human-readable
    #: name instead -- `state_id: "Madhya Pradesh"` where `14` was wanted.
    WRONG_LOOKUP_ID = "WRONG_LOOKUP_ID"
    #: The API's own `invalid_params` named the offending field. Nothing we
    #: derived; the platform said it.
    API_REPORTED_INVALID_PARAM = "API_REPORTED_INVALID_PARAM"
    #: The API rejected a field whose accepted values somebody has since
    #: established and written down. Its own code because the useful reply is
    #: nothing like "please correct it": we can name the value that works.
    FIELD_VALUE_NOT_ACCEPTED = "FIELD_VALUE_NOT_ACCEPTED"
    #: The documented field name is not the one the API reads (2026-10-11).
    WRONG_FIELD_NAME = "WRONG_FIELD_NAME"
    #: The value the API rejected is the one **our own documentation**
    #: prescribes as its example. A defect at our end -- the partner followed
    #: the page -- so it is not filed with the faults in their request.
    DOCUMENTED_EXAMPLE_REJECTED = "DOCUMENTED_EXAMPLE_REJECTED"
    #: A known cause of the status code the partner reported, on this endpoint,
    #: which we could not check ourselves. Never a claim about the cause.
    KNOWN_STATUS_CAUSE = "KNOWN_STATUS_CAUSE"
    WRONG_FIELD_TYPE = "WRONG_FIELD_TYPE"
    #: The value does not match a shape the documentation states -- a 10-digit
    #: mobile that is 8 digits, a `latlong` that is not two numbers.
    WRONG_FIELD_SHAPE = "WRONG_FIELD_SHAPE"
    CONSTRAINT_VIOLATION = "CONSTRAINT_VIOLATION"
    PAYLOAD_UNCONFIRMED = "PAYLOAD_UNCONFIRMED"
    HTTP_ERROR_STATUS = "HTTP_ERROR_STATUS"
    TRANSACTION_ERROR_STATUS = "TRANSACTION_ERROR_STATUS"
    #: A non-zero transaction code that reports **state**, not a fault: `1295`
    #: "This service already exist for the user code". Reported as a statement
    #: near the top of the reply, never as a numbered correction.
    TRANSACTION_STATE = "TRANSACTION_STATE"
    #: The response the partner pasted is one the documentation answers with a
    #: **next step** -- `activate-aeps-fingpay` 1297 "User does not exist" says
    #: to call Onboard User. 31 of the bundle's response types carry one, and
    #: together they are a documented sequencing graph.
    PREREQUISITE_NOT_MET = "PREREQUISITE_NOT_MET"
    #: A field the documentation requires **conditionally** -- `district_discome`
    #: on operator 190 only -- that the request does not carry.
    MISSING_CONDITIONAL_FIELD = "MISSING_CONDITIONAL_FIELD"
    #: The documentation says this endpoint's parameter set is decided by
    #: another call. Not a fault: it names the call that answers it.
    PREREQUISITE_CALL = "PREREQUISITE_CALL"
    #: An `aadhar` field carrying twelve plain digits where the endpoint's own
    #: documentation says RSA-encrypted, Base64-encoded ciphertext.
    AADHAAR_NOT_ENCRYPTED = "AADHAAR_NOT_ENCRYPTED"
    #: A second credential-shaped value in the thread that is not this
    #: partner's. Never quoted, never attributed -- a human reads it.
    FOREIGN_CREDENTIAL_PRESENT = "FOREIGN_CREDENTIAL_PRESENT"
    #: A documented success whose `data` payload is not the shape the
    #: documentation describes -- absent, empty, or a documented list that came
    #: back with no rows. Never reports an individual documented field as
    #: missing: the bundle ships one worked example per endpoint, so a key's
    #: presence is evidence and its absence is not.
    RESPONSE_DATA_SHAPE = "RESPONSE_DATA_SHAPE"
    RULE_ERROR = "RULE_ERROR"
    OUT_OF_SCOPE_ENVIRONMENT = "OUT_OF_SCOPE_ENVIRONMENT"
    SERVICE_ADVISORY = "SERVICE_ADVISORY"


#: Findings that describe **this deployment**, not the partner's request. They
#: stay in the stored result, the run log and the staff notice, and every
#: partner-facing reply is built from `DiagnosisResult.partner_facing()`, which
#: drops them. One set, read by every reply path, so a new path cannot forget.
OPERATOR_ONLY: frozenset[IssueCode] = frozenset({IssueCode.CREDENTIAL_NOT_CONFIGURED})


#: Sort rank for deterministic output ordering.
CATEGORY_RANK: dict[IssueCategory, int] = {
    # First, because every per-partner verdict below is meaningless until we
    # know whose credentials we are comparing against.
    IssueCategory.PARTNER: 0,
    IssueCategory.URL: 1,
    IssueCategory.ENDPOINT: 2,
    IssueCategory.METHOD: 3,
    IssueCategory.AUTH: 4,
    IssueCategory.HEADER: 5,
    IssueCategory.PAYLOAD: 6,
    IssueCategory.RESPONSE: 7,
    # After the response, because the response is what reveals it: the
    # documented next step is read out of the code the API returned.
    IssueCategory.SEQUENCE: 8,
    # After the request itself: a whitelist refusal is worth reading only once
    # the request is known to be well-formed.
    IssueCategory.ACCESS: 9,
    # Ahead of ENGINE but behind everything the partner can act on: an our-end
    # problem is context for the reply, not an item on their to-do list.
    IssueCategory.SERVICE: 10,
    IssueCategory.ENGINE: 11,
}

CONFIDENCE_RANK: dict[Confidence, int] = {
    Confidence.CONFIRMED: 0,
    Confidence.LIKELY: 1,
    Confidence.UNCONFIRMED: 2,
}
