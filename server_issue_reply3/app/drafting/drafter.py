"""Turn a finished diagnosis into a reply draft.

The drafter never sends anything, and it refuses to draft at all for a request
the environment gate ruled out of scope: a production ticket needs a human, and
producing a polished reply for one would be the failure this system is designed
to avoid.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field, replace
from typing import Any

from app.config.environments import CREDENTIALS, EnvironmentProfile
from app.config.masking import never_disclosable_secrets
from app.curlgen.builder import CurlPair, build_pair
from app.diagnosis.context import DiagnosisContext
from app.diagnosis.models import DiagnosisResult
from app.diagnosis.scope import ENVIRONMENT_INDEPENDENT
from app.domain.enums import Confidence
from app.drafting import templates
from app.drafting.guard import GuardVerdict, check, contains_forbidden_value
from app.llm.base import LLMProvider, LLMRequest

logger = logging.getLogger(__name__)

_OUT_OF_SCOPE_RULE = "ENGINE.ENVIRONMENT_SCOPE"

#: A thread carrying more than one partner's Developer Key. Checked before
#: anything else here, because every later branch renders text: an our-end
#: advisory or an unknown environment would refuse for its own reason and hide
#: the one that actually matters, and any branch that drafts would be composing
#: a reply about credentials to a thread where we cannot say whose they are.
_FOREIGN_CREDENTIAL_RULE = "PARTNER.FOREIGN_CREDENTIAL"


@dataclass(frozen=True, slots=True)
class Draft:
    subject: str
    body: str
    curls: CurlPair
    #: Set when no draft should be created; the reason is for the operator log.
    refused_reason: str | None = None
    #: Short machine-readable form of the refusal, for the run outcome.
    refusal_code: str = ""
    #: Which path produced the body -- "template" or "llm".
    source: str = "template"
    guard: GuardVerdict | None = None
    notes: tuple[str, ...] = field(default_factory=tuple)

    @property
    def should_create(self) -> bool:
        return self.refused_reason is None


#: How many distinct endpoints one diagnosis may cover. **Two, not one.**
#:
#: Found in review: refusing above one refused the case `_one_call_only`'s own
#: docstring exists for -- a partner pasted a failing DMT onboard request and
#: attached screenshots of a *different*, successful `fetch-pan` call. Two
#: endpoints, and that path resolves it correctly: the screenshot is the
#: contrast, it is set aside, the exclusion is recorded and the failing call is
#: diagnosed. So is "works for this biller, fails for that one" where the two
#: are on different paths. Refusing both threw away behaviour the project had
#: and documented.
#:
#: What has no answer is the *audit*: the live ticket carried ten endpoints, and
#: there the primary is not merely wrong but **unstable between runs**, because
#: nothing about the choice is meaningful when ten compete for one slot. Two is
#: where a caption, an outcome rank and an evidence rank can still decide; three
#: is where they cannot.
_MAX_CALLS_IN_ONE_DIAGNOSIS = 2


def build_draft(
    context: DiagnosisContext,
    result: DiagnosisResult,
    *,
    subject: str = "",
    llm: LLMProvider | None = None,
    format_profile: dict[str, Any] | None = None,
    allow_our_end: bool = False,
) -> Draft:
    """Build a reply draft.

    ``allow_our_end`` is a deliberate override of the standing "never draft when
    the issue is ours" policy. It exists because a human sometimes decides to
    acknowledge an outage to a waiting partner -- but it must be chosen, never
    the default, and the resulting reply promises nothing and claims no work.
    """
    curls = build_pair(context, result)
    reply_subject = subject if subject.lower().startswith("re:") else f"Re: {subject}".strip()

    if result.has_rule(_FOREIGN_CREDENTIAL_RULE):
        # No automated reply can be right here. If the second key is the
        # partner's own from another environment they need one answer; if it
        # belongs to somebody else they need the opposite, and confirming a
        # foreign key as valid -- or quoting it -- is a disclosure we cannot
        # take back. The diagnosis is recorded; a person decides.
        return Draft(
            subject=reply_subject,
            body="",
            curls=curls,
            refusal_code="foreign_credential",
            refused_reason=(
                "more than one developer key is present in this thread, so at least one "
                "is not this partner's — a person must confirm which account it belongs to"
            ),
        )

    if result.has_rule(_OUT_OF_SCOPE_RULE):
        return Draft(
            subject=reply_subject,
            body="",
            curls=curls,
            refusal_code="production",
            refused_reason=(
                "request is not against staging; automated drafting covers staging only"
            ),
        )

    advisory = context.advisory()
    if advisory is not None and advisory.our_end and not allow_our_end:
        # Standing policy: never send an automated reply where the problem or
        # the fix is on our side. Such a reply either implies work was done that
        # nobody did, or tells the partner to retry something that will fail
        # again -- false either way, and carrying the authority of support.
        # A human owns this one; the diagnosis is still recorded for them.
        return Draft(
            subject=reply_subject,
            body="",
            curls=curls,
            refusal_code="our_end",
            refused_reason=f"our-end issue: {advisory.summary}",
        )

    if result.has_rule(_DOCS_EXAMPLE_RULE) and not result.has_rule(_KNOWN_VALUE_RULE):
        # Our own documentation prescribed the value the API refused, and
        # nobody has established what it does accept. The standing rule applies
        # in full: there is nothing to tell the partner to change, they
        # followed the page, and a reply listing corrections would be false
        # with the authority of support.
        #
        # **Conditional on `PAYLOAD.KNOWN_VALUE` deliberately**, and this is the
        # one place the standing rule is read narrowly. Where the accepted value
        # *is* on record the reply is "send this instead; our page is wrong and
        # we are correcting it" -- which implies no work nobody did, and will
        # not fail on retry, so neither half of the rule's own justification
        # holds. CLAUDE.md already argues the same way about this endpoint: a
        # blanket our-end advisory on `aeps-fingpay/activate` was reviewed
        # **false** because it "would remove the project's highest-value
        # drafting path".
        return Draft(
            subject=reply_subject,
            body="",
            curls=curls,
            refusal_code="our_end",
            refused_reason=(
                "the value the API rejected is the one our own documentation gives as its "
                "example, and we do not hold a value it accepts — the partner followed the "
                "page, so a person must answer this and the page needs correcting"
            ),
        )

    if _an_unexplained_response(context, result):
        # E3. The partner's *Get All Service* call is correct in every
        # particular; their whole complaint is `RESPONSE : 204 - NO CONTENT`.
        # Every rule that can speak here judges the request, and the request is
        # fine -- so the diagnosis comes back empty and the reply is a "these
        # are correct" list that never mentions the 204.
        #
        # `HttpStatusRule` has nothing to say about a 2xx, and a documented
        # endpoint answering 204 where its spec promises a body is a real
        # finding. Until there is a rule for it -- `RESPONSE.DATA_SHAPE`, which
        # is its own phase -- this shape has no answerable reply in it, and
        # saying so is better than a reply whose only content is that nothing
        # we can check is wrong.
        #
        # Deliberately narrow: it needs a pasted response *and* an empty
        # diagnosis. A ticket with any finding at all has something to say, even
        # where what it says is thin -- that is E5, and E5 is a rule, not a
        # gate.
        return Draft(
            subject=reply_subject,
            body="",
            curls=curls,
            refusal_code="unexplained_response",
            refused_reason=(
                "the request is correct as far as we can check it and no rule explains the "
                "response the partner reported — there is nothing to reply with"
            ),
        )

    if context.request.distinct_calls > _MAX_CALLS_IN_ONE_DIAGNOSIS:
        # D2. The evidence layer, the diagnosis and the drafter are all built on
        # one call per thread: extraction fuses per field, `diagnose` runs on a
        # single request, and one corrected cURL comes out. `_one_call_only`
        # keeps a primary and sets the rest aside -- what it cannot do is hold a
        # second call.
        #
        # A bulk audit walks straight through it. One live attachment described
        # ten distinct problems on ten endpoints; the draft addressed one, and
        # that one did not exist -- a balance-API error reported against the
        # activate endpoint, asking the partner to remove four fields that are
        # correct on their own endpoints.
        #
        # The same asymmetry every gate here argues from: a refusal costs one
        # manual reply on a ticket that needs a person anyway, while drafting
        # costs a confident, specific answer about a request nobody sent.
        #
        # Placed **below** the advisory gate on purpose. Both refuse, so nothing
        # unsafe is drafted either way, but during one of our own outages
        # `refused_our_end` is the outcome an operator is watching for, and
        # reporting a two-endpoint thread as `multiple_calls` instead would mask
        # it -- the same reasoning that puts `PARTNER.FOREIGN_CREDENTIAL` first.
        return Draft(
            subject=reply_subject,
            body="",
            curls=curls,
            refusal_code="multiple_calls",
            refused_reason=(
                f"this thread describes {context.request.distinct_calls} different API "
                "calls; a diagnosis covers one request, so a person must split it"
            ),
        )

    if not context.environment_confirmed and not _stands_without_the_environment(result):
        # Learned from a live run. With no confirmed environment every correct
        # value is withheld, and the draft becomes a wall of "please confirm
        # which environment you are integrating on" -- no use to the partner,
        # and a liability if someone sends it without reading. The diagnosis is
        # still recorded; only the reply is left to a human.
        #
        # **But only when there is nothing else to say.** Refusing whenever the
        # environment was unknown threw away every finding that did not depend
        # on it: a wrong HTTP method, a required field the documentation names,
        # a `wadh` the Guide states, a field the API's own `invalid_params`
        # rejected. Those are true whichever environment the partner meant, and
        # the engine's own comment says so -- yet this gate discarded them,
        # making `refused_environment_unknown` the largest outcome in the log
        # by four times over. A partial answer with an honest question attached
        # beats silence; a wall of placeholders does not.
        return Draft(
            subject=reply_subject,
            body="",
            curls=curls,
            refusal_code="environment_unknown",
            refused_reason=(
                "could not establish which environment this request is against, and nothing "
                "in the request is provably wrong independently of it"
            ),
        )

    if not context.environment_confirmed:
        # Everything that survived the gate above is reported -- and everything
        # that depends on the environment is **not**, because judging it needed
        # a profile we could not choose.
        #
        # Withholding the credential *values* is not enough on its own, and
        # that was the trap: the URL rules state concrete constants, so a first
        # cut of this drafted "please use staging.eko.in" and "please use port
        # 25004" to a partner who might be live on production. And a credential
        # compared against UAT constants is not merely unquotable, it is
        # unjudgeable -- "your developer key is incorrect" is false if they are
        # on production with their own key.
        result = _environment_independent_view(result)
        curls = build_pair(context, result)

    curls = _with_probe_command(curls, result)
    # I5. After the curls, which still see every finding; before anything a
    # partner or a model reads.
    result = result.partner_facing()
    endpoint = context.endpoint
    baseline = templates.render(
        result,
        curls,
        endpoint_name=endpoint.name if endpoint else None,
        # The documentation is the source of truth, so the reply points at it
        # rather than paraphrasing it.
        docs_url=endpoint.docs_url if endpoint and endpoint.docs_url else None,
        advisory=advisory,
    )

    if llm is None:
        return _contained(
            context,
            Draft(subject=reply_subject, body=baseline, curls=curls, source="template"),
        )

    body, source, verdict, notes = _rewrite(context, result, baseline, llm, format_profile)
    return _contained(
        context,
        Draft(
            subject=reply_subject,
            body=body,
            curls=curls,
            source=source,
            guard=verdict,
            notes=notes,
        ),
    )


#: Rule id prefixes whose verdicts hold whichever environment the partner
#: meant, because they are answered from the documentation or from the
#: partner's own response rather than from an environment profile.
#:
#: The excluded ones are excluded for cause: `URL.HOST`, `URL.PORT` and
#: `URL.API_VERSION` compare against a profile's constants; `AUTH.*` compares
#: against its credentials; `PARTNER.*` and `ACCESS.*` exist only in
#: production. Every one of those would be answering a question we cannot ask
#: yet.


_PLACEHOLDER = re.compile(r"<[^<>\n]+>")


def _with_probe_command(curls: CurlPair, result: DiagnosisResult) -> CurlPair:
    """Show the command we actually sent, beside the response it got.

    When our own call produced a response the reply prints, the corrected
    command *is* that call, rendered for the partner. Two different commands in
    one reply -- one we built from findings, one we ran -- would leave the
    partner guessing which the response belongs to.
    """
    probe = result.probe
    if probe is None or not probe.shows_response or not probe.curl or curls.corrected is None:
        return curls
    return replace(
        curls,
        corrected=probe.curl,
        placeholders=tuple(dict.fromkeys(_PLACEHOLDER.findall(probe.curl))),
    )


def _environment_independent_view(result: DiagnosisResult) -> DiagnosisResult:
    """The same diagnosis with every environment-dependent verdict removed.

    A *view* for drafting only. The stored `DiagnosisResult` keeps everything,
    because the audit record must say what was compared even where the reply
    must not repeat it -- and the `diagnosis_id` is computed from the context,
    not from this, so idempotency is unaffected.

    The credential *checks* go too. "The following are correct and need no
    change" reads the check records, and a credential that matched a UAT
    constant on a ticket that might be production has not been shown correct.
    """
    kept = tuple(
        # `prerequisite_command` is stripped, and that is the point of doing
        # this per issue rather than by filtering. `PAYLOAD.LOOKUP_ID` is
        # genuinely environment-independent -- a state name where a numeric id
        # belongs is wrong everywhere -- but the command it attaches is built
        # from `profile.base_url()`, and with the environment unknown the
        # loaded profile is staging. So the finding stayed and printed
        # `curl 'https://staging.eko.in:25004/ekoapi/v3/...get-states'` into
        # the reply: verbatim the failure this whole block exists to prevent.
        replace(issue, prerequisite_command="")
        for issue in result.issues
        if issue.rule_id.startswith(ENVIRONMENT_INDEPENDENT)
    )
    return replace(
        result,
        issues=kept,
        checks=tuple(
            c for c in result.checks if not c.rule_id.startswith(("AUTH.", "PARTNER."))
        ),
        missing_information=tuple(
            m for m in result.missing_information if not _names_a_credential(m)
        ),
        asks=(*result.asks, _WHICH_ENVIRONMENT),
    )


#: Read by the our-end gate above. Named rather than inlined because the pair
#: only means anything together: one says our documentation is at fault, the
#: other says we can still answer.
_DOCS_EXAMPLE_RULE = "PAYLOAD.DOCUMENTED_EXAMPLE_REJECTED"
_KNOWN_VALUE_RULE = "PAYLOAD.KNOWN_VALUE"


#: The one question that unblocks everything else on such a ticket.
_WHICH_ENVIRONMENT = (
    "whether this request is against the staging (UAT) environment or production — "
    "the correct host, port and credentials differ between them, so we have not "
    "commented on those above"
)


def _names_a_credential(text: str) -> bool:
    return any(spec.canonical in text for spec in CREDENTIALS)


def _stands_without_the_environment(result: DiagnosisResult) -> bool:
    """Whether anything proven here would survive learning the environment.

    `CONFIRMED` only. A `LIKELY` or `UNCONFIRMED` finding is not enough to
    carry a reply on its own -- and a reply built from those, under an
    environment we could not establish, is exactly the wall of hedges the
    refusal exists to prevent.
    """
    return any(
        issue.rule_id.startswith(ENVIRONMENT_INDEPENDENT)
        and issue.confidence is Confidence.CONFIRMED
        for issue in result.issues
    )


def never_disclose(context: DiagnosisContext) -> tuple[str, ...]:
    """Values that may not appear in a reply under any configuration.

    First, the production Authenticator Key. It is the input to every signature
    the partner generates, it is never a request header, and unlike a Developer
    Key there is no circumstance in which quoting it back is helpful.

    Then our own infrastructure secrets -- the MySQL password, the SSH hop
    passwords, the Groq key, the Gmail client secret and refresh token. None can
    reach a draft by any route we know of, which is exactly why they belong
    here: the whole point of this pass is the route nobody predicted. A
    partner-facing value is deliberately *not* on the list, because the staging
    credentials are registered secrets that a confirmed-staging reply is meant
    to state -- see `masking.register_infrastructure_secret`.
    """
    return never_disclose_for(context.profile)


def never_disclose_for(profile: EnvironmentProfile) -> tuple[str, ...]:
    """`never_disclose` for a caller that has a profile but no diagnosis context.

    The documentation-answer path is one: it validated its outbound text with an
    empty list, so it was the one send path whose last check was weaker than its
    siblings'. Nothing the rest of this module knows reaches it today, which is
    exactly the kind of route that list exists for.
    """
    forbidden = list(never_disclosable_secrets())
    key = profile.access_key
    if key:
        forbidden.append(key.reveal())
    # Sorted so the violation indices a guard reports are stable across runs.
    return tuple(sorted(set(forbidden)))


def _contained(context: DiagnosisContext, draft: Draft) -> Draft:
    """Last check before a draft leaves this module.

    Refuses rather than redacts. A draft that reached this point holding a value
    it must never hold has a bug behind it, and quietly stripping the value
    would hide the bug while shipping whatever else that code path got wrong.
    """
    violations = contains_forbidden_value(draft.body, never_disclose(context))
    if not violations:
        return draft
    logger.error("draft withheld: %s", "; ".join(violations))
    return Draft(
        subject=draft.subject,
        body="",
        curls=draft.curls,
        source=draft.source,
        guard=GuardVerdict(False, violations),
        notes=draft.notes,
        refusal_code="secret_containment",
        refused_reason=(
            "the generated draft contained a value that must never be sent to a partner; "
            "this is a bug and needs a maintainer"
        ),
    )


def _rewrite(
    context: DiagnosisContext,
    result: DiagnosisResult,
    baseline: str,
    llm: LLMProvider,
    format_profile: dict[str, Any] | None,
) -> tuple[str, str, GuardVerdict | None, tuple[str, ...]]:
    """Ask the LLM to improve the wording, then verify it changed nothing else."""
    secrets = _secret_tokens(context)
    endpoint = context.endpoint

    response = llm.complete(
        LLMRequest(
            instruction="rewrite",
            # Masked as well as the draft: the findings carry the same values in
            # `expected_value` and `solution`, and masking only the prose would
            # have leaked them through the structured payload.
            diagnosis=_mask_obj(result.to_json_obj(), secrets),
            draft=_apply(baseline, secrets),
            endpoint=_endpoint_summary(endpoint),
            format_profile=format_profile or {},
        )
    )
    if not response.ok:
        return baseline, "template", None, (f"llm unavailable: {response.failed_reason}",)

    # A placeholder the model added is a real value the baseline never printed:
    # `_unmask` substitutes every occurrence, not only the ones `_apply` made.
    # Contained today because the production Authenticator Key never enters
    # `secrets`, but a count check is what makes that a property rather than luck.
    masked_baseline = _apply(baseline, secrets)
    extra = [
        token
        for token in secrets
        if response.text.count(token) > masked_baseline.count(token)
    ]
    if extra:
        verdict = GuardVerdict(
            False, tuple(f"the rewrite added a {token} placeholder" for token in extra)
        )
        logger.warning("fact guard rejected the rewritten draft: %s", verdict.summary)
        return baseline, "template", verdict, (f"guard rejected: {verdict.summary}",)

    candidate = _unmask(response.text, secrets)
    verdict = check(candidate, baseline, result, never_disclose(context))
    if not verdict.ok:
        logger.warning("fact guard rejected the rewritten draft: %s", verdict.summary)
        return baseline, "template", verdict, (f"guard rejected: {verdict.summary}",)
    return candidate, "llm", verdict, ()


def _secret_tokens(context: DiagnosisContext) -> dict[str, str]:
    """token -> real value, for every sensitive credential this profile holds.

    Built from the profile rather than by scanning the text, so a value that
    appears only in the structured findings is masked too.
    """
    tokens: dict[str, str] = {}
    for spec in CREDENTIALS:
        if not spec.sensitive:
            continue
        value = context.profile.expected_credential(spec.canonical)
        if not value.is_empty:
            tokens[f"{{{{SECRET:{spec.canonical}}}}}"] = value.reveal()
    return tokens


def _apply(text: str, secrets: dict[str, str]) -> str:
    for token, raw in secrets.items():
        text = text.replace(raw, token)
    return text


def _unmask(text: str, secrets: dict[str, str]) -> str:
    for token, raw in secrets.items():
        text = text.replace(token, raw)
    return text


def _mask_obj(value: Any, secrets: dict[str, str]) -> Any:
    """Recursively mask every string in a nested structure."""
    if isinstance(value, str):
        return _apply(value, secrets)
    if isinstance(value, dict):
        return {key: _mask_obj(item, secrets) for key, item in value.items()}
    if isinstance(value, list):
        return [_mask_obj(item, secrets) for item in value]
    return value


def _endpoint_summary(endpoint) -> dict[str, Any]:
    """One endpoint spec, trimmed. Never the registry, never the bundle."""
    if endpoint is None:
        return {}
    return {
        "name": endpoint.name,
        "method": endpoint.method,
        "path": endpoint.path,
        "summary": endpoint.summary,
        "docs_url": endpoint.docs_url,
        "required_headers": [h.name for h in endpoint.required_headers()],
        "required_params": [p.name for p in endpoint.required_params()],
    }


def _an_unexplained_response(context: DiagnosisContext, result: DiagnosisResult) -> bool:
    """A response was reported and the diagnosis found nothing at all.

    Both halves are required. Without the response this is the ordinary
    "everything you sent looks right" ticket, which is a fair thing to say.
    Without the empty diagnosis there is something in the reply worth reading.
    """
    if result.issues:
        return False
    response = context.response
    if response is None:
        return False
    return bool(
        response.http_status is not None or response.body or (response.raw_body or "").strip()
    )


def build_multi_draft(
    calls: list[tuple[DiagnosisContext, DiagnosisResult]],
    *,
    subject: str = "",
    allow_our_end: bool = False,
) -> Draft:
    """One reply answering several calls, one section each.

    D2's other half. `build_draft` refuses a thread describing three or more
    endpoints (`refused_multiple_calls`) because everything below it is built
    on one call: extraction fuses per field, `diagnose` runs on a single
    request, one corrected cURL comes out. That refusal is still right for what
    it was measuring -- a *fused* diagnosis of ten calls is confidently wrong --
    but the honest answer to a bulk audit is to diagnose each call and say so,
    which is what `normalize_calls` now makes possible.

    Every gate below is **thread-level and refuses the whole reply**, which is
    deliberate in each case:

    * a second Developer Key belongs to the thread, not to a call;
    * an our-end advisory on any one of the endpoints means drafting
      partner-fault findings during our own outage, which the standing owner
      rule forbids -- and a reply that answers nine calls and silently omits
      the tenth is worse than one manual reply;
    * an environment we could not establish makes every credential and URL
      verdict unjudgeable on **all** of them, since they share a host.

    There is no LLM rewrite on this path. See `templates.render_sections`.
    """
    reply_subject = subject if subject.lower().startswith("re:") else f"Re: {subject}".strip()
    blank = CurlPair(original="", corrected="")
    if not calls:
        # Never reached from the orchestrator, which checks the call count
        # first. Explicit anyway: a caller handing this an empty list has a bug,
        # and an empty reply is the one outcome that must not be drafted.
        return Draft(
            subject=reply_subject,
            body="",
            curls=blank,
            refusal_code="multiple_calls",
            refused_reason="no calls were resolved from this thread",
        )

    refusal = _thread_level_refusal(calls, allow_our_end=allow_our_end)
    if refusal is not None:
        code, reason = refusal
        return Draft(
            subject=reply_subject,
            body="",
            curls=blank,
            refusal_code=code,
            refused_reason=reason,
        )

    sections: list[templates.Section] = []
    for context, result in calls:
        endpoint = context.endpoint
        sections.append(
            templates.Section(
                heading=_call_heading(context),
                result=result.partner_facing(),
                curls=build_pair(context, result),
                endpoint_name=endpoint.name if endpoint else None,
                docs_url=endpoint.docs_url if endpoint and endpoint.docs_url else None,
            )
        )

    # Checked against **every** call's context, not the first. This used to say
    # the gate above had refused unless every call agreed on the environment,
    # but `_thread_level_refusal` only requires each to be *confirmed*: a thread
    # can mix a staging call with a production one, and the production call's
    # profile carries that partner's Authenticator Key, which the first call's
    # `never_disclose` knows nothing about.
    draft = Draft(
        subject=reply_subject,
        body=templates.render_sections(sections),
        curls=sections[0].curls,
        source="template",
        notes=(f"answered {len(sections)} calls in one reply",),
    )
    for context, _result in calls:
        draft = _contained(context, draft)
        if draft.refusal_code:
            break
    return draft


def _thread_level_refusal(
    calls: list[tuple[DiagnosisContext, DiagnosisResult]],
    *,
    allow_our_end: bool,
) -> tuple[str, str] | None:
    """The gates that hold for the whole thread, in `build_draft`'s own order.

    Same order for the same reason: `PARTNER.FOREIGN_CREDENTIAL` first so a
    refusal for another reason cannot hide it, then the advisory, so that
    during one of our own outages `refused_our_end` is the outcome an operator
    sees.
    """
    for _context, result in calls:
        if result.has_rule(_FOREIGN_CREDENTIAL_RULE):
            return (
                "foreign_credential",
                (
                    "more than one developer key is present in this thread, so at least "
                    "one is not this partner's — a person must confirm which account it "
                    "belongs to"
                ),
            )

    if not allow_our_end:
        for context, _result in calls:
            advisory = context.advisory()
            if advisory is not None and advisory.our_end:
                return ("our_end", f"our-end issue: {advisory.summary}")

    for _context, result in calls:
        if result.has_rule(_OUT_OF_SCOPE_RULE):
            return (
                "production",
                (
                    "request is not against staging; automated drafting covers staging "
                    "only"
                ),
            )

    if not all(context.environment_confirmed for context, _result in calls):
        # Not the scoped version `build_draft` uses. That one keeps a reply
        # alive on a single call by stripping every environment-dependent
        # verdict and asking one question; across several calls it would
        # produce a reply whose every section had been hollowed out and the
        # same question repeated at the end of each. One question, once, from a
        # person.
        return (
            "environment_unknown",
            (
                "could not establish which environment these requests are against, and "
                "a reply covering several calls cannot ask that question once per section"
            ),
        )
    return None


def _call_heading(context: DiagnosisContext) -> str:
    """How a section names the call it answers.

    The documented endpoint name where we have one, because that is what the
    partner's own heading in the audit says. The method and path underneath it
    either way -- two calls to one endpoint are ordinary, and a section a reader
    cannot match to the call they asked about is a section they skip.
    """
    endpoint = context.endpoint
    method = context.request.method or (endpoint.method if endpoint else "") or ""
    path = context.endpoint_path or ""
    where = " ".join(part for part in (method, path) if part)
    if endpoint is not None:
        return f"{endpoint.name} — {where}" if where else endpoint.name
    return where or "an unidentified call"
