"""A partner answering the list of credentials we asked them for.

The reply we send when a request arrives without its auth headers ends with
"please send them so we can validate the request", and partners answer it the
obvious way -- one label per line, the value after a dash:

    Developer Key - ad81a1...
    Secret Key - AYiW7RE6...
    Secret Key Timestamp - 1788774401425

Until this was handled, none of that was evidence. The separator pattern took
``:`` and ``=`` only, so a follow-up written this way normalised to exactly the
request we had already seen, fingerprinted identically, and was skipped as a
duplicate -- so the partner who did precisely what we asked got silence, and the
thread's own log line said `an identical diagnosis was already handled`.

Nothing here changes the duplicate gate. It stays keyed on the evidence, which
is the right key; the bug was that the evidence never moved.
"""

from __future__ import annotations

import pytest

from app.diagnosis.context import build_context
from app.domain.models import Message, Thread
from app.evidence.normalizer import normalize

ASKED = (
    "Dear Partner,\n\n"
    "The following were not present in what you shared. Please send them so\n"
    "we can validate the request:\n\n"
    "- Developer Key\n- Secret Key\n- Secret Key Timestamp\n"
)

REQUEST = (
    "Getting below error in payout api\n"
    "url: https://api.eko.in:25002/ekoicici/v3/user/payment/fund-transfer\n"
    'req: {"amount":"10","initiator_id":"7000029853","user_code":"212312312"}\n'
    'resp: {"response_status_id":1,"status":21,"message":"Customer not allowed"}\n'
)


def thread_of(*bodies: str) -> Thread:
    return Thread(
        thread_id="t",
        messages=tuple(
            Message(message_id=f"m{i + 1}", body=body) for i, body in enumerate(bodies)
        ),
    )


def test_an_em_dash_separates_a_label_from_its_value():
    """The exact shape Outlook produces when a partner types "Key - value"."""
    request, _ = normalize(
        thread_of(
            "Sharing the requested details\n\n"
            "Developer Key — fe129a793db74ccbb6f273bc8b8129b5\n"
            "Secret Key — AYiW7RE6+lqvBnXu2FzPYGc25C2eTByFNAvE6GBY9qk=\n"
            "Secret Key Timestamp — 1788774401425\n"
        )
    )
    assert request.header("developer_key") == "fe129a793db74ccbb6f273bc8b8129b5"
    assert request.header("secret-key") == "AYiW7RE6+lqvBnXu2FzPYGc25C2eTByFNAvE6GBY9qk="
    assert request.header("secret-key-timestamp") == "1788774401425"


def test_an_en_dash_and_a_spaced_hyphen_separate_too():
    request, _ = normalize(
        thread_of(
            "Developer Key – fe129a793db74ccbb6f273bc8b8129b5\n"
            "Secret Key Timestamp - 1788774401425\n"
        )
    )
    assert request.header("developer_key") == "fe129a793db74ccbb6f273bc8b8129b5"
    assert request.header("secret-key-timestamp") == "1788774401425"


def test_a_hyphen_inside_a_label_is_not_a_separator():
    """`secret-key: abc` must still read as one label, not `secret` then `key`."""
    request, _ = normalize(thread_of("secret-key: abcdef123456\n"))
    assert request.header("secret-key") == "abcdef123456"


def test_a_hyphen_without_spaces_does_not_separate():
    """`developer_key-value` is one token; splitting it invents a credential."""
    request, _ = normalize(thread_of("developer_key-fe129a793db74ccbb6f273bc8b8129b5\n"))
    assert request.header("developer_key") is None


def test_our_own_bulleted_ask_is_not_read_as_labelled_values():
    """The list we send is `- Developer Key` on consecutive lines.

    A dash separator that may cross a newline joins each label to the *next*
    bullet and reads `Secret` as the developer key -- a credential invented out
    of the mail that asked for one, in the message shape most likely to be on
    the thread. Kept as a test because the pattern is one character from it.
    """
    request, _ = normalize(thread_of(ASKED))
    assert request.header("developer_key") is None
    assert request.header("secret-key") is None


def test_a_non_answer_never_becomes_the_request_url():
    """"API Endpoint - shared by eko team" answers nothing.

    The value group is a single token, so this arrives as `shared`. Emitted, it
    becomes the request URL and the corrected command we hand back points at a
    host called `shared` -- worse than having no URL at all, which at least
    produces an honest question.
    """
    request, _ = normalize(
        thread_of(
            "url: https://api.eko.in:25002/ekoicici/v3/user/payment/fund-transfer\n"
            "API Endpoint — shared by eko team\n"
            "Request Body — shared by eko team\n"
            "HTTP Method — POST\n"
        )
    )
    assert request.url.endswith("/ekoicici/v3/user/payment/fund-transfer")
    assert request.method == "POST"


def test_a_path_only_endpoint_is_still_accepted():
    """The guard rejects prose, not a real answer typed without a host."""
    request, _ = normalize(thread_of("API Endpoint — /ekoicici/v3/user/payment/fund-transfer\n"))
    assert request.url is not None
    assert "/ekoicici/v3/user/payment/fund-transfer" in request.url


def test_supplying_the_asked_for_credentials_moves_the_fingerprint(registry, profile):
    """The end-to-end guarantee: the follow-up is no longer a duplicate.

    `processed_thread` is keyed on (thread_id, diagnosis_id). Both threads below
    are the same ticket; the second has the partner's answer appended. If the
    fingerprints matched, the answer would be skipped forever.
    """
    before, _ = normalize(thread_of(REQUEST, ASKED))
    after, _ = normalize(
        thread_of(
            REQUEST,
            ASKED,
            "Sharing the requested details\n\n"
            "Developer Key — fe129a793db74ccbb6f273bc8b8129b5\n"
            "Secret Key — AYiW7RE6+lqvBnXu2FzPYGc25C2eTByFNAvE6GBY9qk=\n"
            "Secret Key Timestamp — 1788774401425\n",
        )
    )
    assert before.header("developer_key") is None
    assert after.header("developer_key") == "fe129a793db74ccbb6f273bc8b8129b5"

    one = build_context(request=before, profile=profile, registry=registry, response=None)
    two = build_context(request=after, profile=profile, registry=registry, response=None)
    assert one.fingerprint() != two.fingerprint()


# -- every other shape an answer arrives in ---------------------------------
#
# One partner types a colon, the next an arrow, the next pastes a spreadsheet
# column. The label set is closed and small, so the cost of accepting a
# separator is bounded; the cost of missing one is a thread that can never be
# answered, because the evidence never moves and the duplicate gate holds it
# shut forever.

KEY = "fe129a793db74ccbb6f273bc8b8129b5"


@pytest.mark.parametrize(
    "body",
    [
        f"Developer Key: {KEY}",
        f"Developer Key — {KEY}",
        f"Developer Key – {KEY}",
        f"Developer Key - {KEY}",
        f"Developer Key -> {KEY}",
        f"Developer Key => {KEY}",
        f"Developer Key → {KEY}",
        f"Developer key is {KEY}",
        f"Developer key is: {KEY}",
        f"1. Developer Key: {KEY}",
        f"1) Developer Key - {KEY}",
        f"* Developer Key - {KEY}",
        f"| Developer Key | {KEY} |",
        f"Developer Key\t{KEY}",
        f"Developer Key    {KEY}",
        f"**Developer Key**: {KEY}",
        f"Developer Key\n{KEY}",
    ],
    ids=[
        "colon", "em-dash", "en-dash", "spaced-hyphen", "arrow", "fat-arrow",
        "unicode-arrow", "is", "is-colon", "numbered", "numbered-dash",
        "bulleted-dash", "pipe-table", "tab", "aligned-columns", "bold",
        "value-on-the-next-line",
    ],
)
def test_every_answer_shape_is_read(body):
    request, _ = normalize(thread_of(body))
    assert request.header("developer_key") == KEY


def test_a_fat_arrow_does_not_capture_its_own_tail():
    """`=>` used to match the `=` branch and emit `>` as the credential.

    A miss is recoverable -- we ask again. A confidently wrong value is not: it
    reaches the partner as "the developer key you sent", naming a value nobody
    ever sent.
    """
    request, _ = normalize(thread_of(f"Developer Key => {KEY}"))
    assert request.header("developer_key") != ">"


@pytest.mark.parametrize(
    "body",
    [
        "The developer key is not working on production",
        "developer key is wrong",
        "The developer key is generated from the dashboard",
        "- Developer Key\n- Secret Key\n- Secret Key Timestamp",
        "Developer Key\n\nThanks & Regards",
        "Developer Key\nThanks",
        "Developer Key\nplease share it soon",
        "Developer Key was rotated yesterday",
        "Developer Key      pending",
        f"Developer Key\n\n{KEY}",
        f"Developer Key\nSecret Key\n{KEY}",
    ],
    ids=[
        "is-not-working", "is-wrong", "is-generated", "our-own-ask",
        "label-then-signoff", "label-then-word", "label-then-sentence",
        "single-space-prose", "column-with-a-word", "value-two-lines-down",
        "two-labels-one-value",
    ],
)
def test_no_prose_shape_invents_a_credential(body):
    """The weak separators are also ordinary English, and the bare-label shape
    has no punctuation vouching for it at all. Each of these would put a value
    nobody sent into the evidence index, and every verdict downstream would then
    be about that value -- which is worse than reading nothing, because reading
    nothing produces an honest question."""
    request, _ = normalize(thread_of(body))
    assert request.header("developer_key") is None
    assert request.header("secret-key") is None


def test_a_full_answer_under_our_own_bulleted_ask():
    """The whole point, end to end: our list, answered value-under-label."""
    request, _ = normalize(
        thread_of(
            REQUEST,
            ASKED,
            "Sharing the requested details\n\n"
            "Developer Key\n"
            "fe129a793db74ccbb6f273bc8b8129b5\n"
            "Secret Key\n"
            "AYiW7RE6+lqvBnXu2FzPYGc25C2eTByFNAvE6GBY9qk=\n"
            "Secret Key Timestamp\n"
            "1788774401425\n",
        )
    )
    assert request.header("developer_key") == "fe129a793db74ccbb6f273bc8b8129b5"
    assert request.header("secret-key") == "AYiW7RE6+lqvBnXu2FzPYGc25C2eTByFNAvE6GBY9qk="
    assert request.header("secret-key-timestamp") == "1788774401425"
