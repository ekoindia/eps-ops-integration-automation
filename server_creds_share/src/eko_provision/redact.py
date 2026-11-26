"""The module that makes INV-3 true: no secret is ever logged, printed, or written to an
artifact.

Everything else in this codebase logs freely and trusts this to scrub.  That inversion is
deliberate -- asking every call site to remember which of its locals is sensitive is a rule that
gets broken the first time someone adds a debug line at 2am.

Two layers, because either alone leaks:

1. **Literal registration.**  ``config.load()`` registers every configured secret up front, so
   the exact bytes of the MySQL password can never survive a log line, wherever they surface --
   inside a connection-error string, a subprocess argv, a traceback.
2. **Pattern fallback.**  Secrets that only exist at runtime were never registered and never
   could be: the 15-char password we generate, the User Key we harvest, the authenticator we
   decode.  Those are caught by shape.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path
from typing import Final

REDACTION_MARKER: Final = "***REDACTED***"

#: Registering a short string would turn every log line into confetti -- "a" appears everywhere.
#: Real credentials in this system are all comfortably longer than this.
MIN_LENGTH: Final = 4

#: Shape-based fallback for secrets that are never registered because they are born mid-run.
#: Ordered most-specific first; each is applied to every string that passes through ``scrub``.
PATTERNS: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    # Google OAuth refresh token -- what bin/build_gmail_token.py mints.
    ("google_refresh_token", re.compile(r"1//[A-Za-z0-9_\-]{20,}")),
    # Google OAuth client secret.
    ("google_client_secret", re.compile(r"GOCSPX-[A-Za-z0-9_\-]{10,}")),
    # Google OAuth access token.
    ("google_access_token", re.compile(r"ya29\.[A-Za-z0-9_\-]{20,}")),
    # The decoded authenticator key, e.g. 691ac2b1-39ff-b3c0-5166-8f52232f1b8a.
    (
        "uuid",
        re.compile(
            r"(?<![0-9a-fA-F])[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
            r"(?![0-9a-fA-F])",
            re.I,
        ),
    ),
    # 3scale User Key: a bare run of lowercase hex.  32 is the observed length; allow longer.
    #
    # **The delimiter is "not another hex digit", NOT `\b`.**  `\b` was the original spelling and
    # it leaked, because `_` is a word character: in
    # `__developer_key:c4f1a2…9d0b__initiator_id:…` there is no word boundary between the key and
    # the trailing `__`, so the pattern never fired and a live User Key was written to disk.
    # Found in the real corpus by a byte-level audit of the database file -- every unit test
    # passed throughout, because every test case happened to surround the key with spaces.
    #
    # The same hole swallowed `key=<hex>X` (a letter immediately after) and `_<hex>_`.  The
    # html2text pass makes underscore-adjacency ordinary rather than exotic: HTML credential mail
    # flattens into exactly that shape.
    #
    # A hex-digit lookaround instead matches the *maximal* hex run and cares about nothing else,
    # so any surrounding punctuation, underscore or letter still delimits it.  Over-redaction
    # stays deliberate (a CloudFront digest is indistinguishable from a User Key by shape).
    # **Case-insensitive**, and that was not the original spelling either. `[0-9a-f]` matched only
    # lowercase, so `JSESSIONID=F5CEDEBF13669E234190EA568D9D9CD1` -- an uppercase session cookie
    # pasted inside a curl command -- was stored verbatim. 455 of them reached the corpus before a
    # case-insensitive scan of the file found them. A session id is a bearer credential; it does
    # not stop being one for being written in capitals.
    #
    # This is the same defect as the `\b` one, one layer along: the pattern described the shape we
    # expected a 3scale User Key to arrive in, rather than the shape a credential can take in mail
    # somebody else typed.
    # Content class is case-insensitive; the LOOKAROUNDS stay hex-only. Widening those to
    # `[0-9a-zA-Z]` as well silently undid the underscore-adjacency fix -- `key=<hex>X` stopped
    # matching, because a trailing letter then blocks it. The two rules are independent: what
    # counts as a hex digit, and what counts as the end of the run.
    (
        "user_key",
        re.compile(r"(?<![0-9a-fA-F])[0-9a-fA-F]{32,}(?![0-9a-fA-F])"),
    ),
    # Session identifiers, labelled. Caught by shape above when they are 32+ hex, and by label
    # when they are not -- Tomcat's are 32 hex, but nothing guarantees that of the next one, and a
    # short session id is exactly as much of a bearer token as a long one.
    # The value class includes `=` deliberately. Without it, `Set-Cookie: sessionid=abc123XYZ789`
    # matched the label `Set-Cookie:` and then stopped the value at the `=`, so it redacted the
    # WORD "sessionid" and published the secret immediately after it. Letting the value span the
    # `=` means a cookie header is consumed whole; `;` and whitespace still terminate it, so
    # `Cookie: a=1; b=2` does not swallow the line.
    #
    # **It ended in a `(?P=quote)` backreference until 2026-09-22, and failed OPEN** -- the
    # incident-eight trap, fixed in `request_signature` below and nowhere else. A quoted value
    # the class could not span (`"aB3+dEf/gHi9="`: `+` and `/`) never reached its closing quote,
    # so the match was abandoned and the id went out whole. `Set-Cookie: JSESSIONID="…"` was
    # worse: the label alternative `jsessionid=` could not match, `set-cookie:` did, and it
    # redacted the word JSESSIONID and published the value right after it. Same two-branch
    # shape as `request_signature` now, and `["']?` before the separator so a JSON key --
    # `"sessionid": "…"`, where the character after the label is its own quote -- is a label.
    (
        "session_id",
        re.compile(
            r"(?P<label>(?:jsessionid|phpsessid|sessionid|session_id|set-cookie|cookie)"
            r"[\"']?\s*[=:]\s*)"
            # Quoted: to the matching quote when the line has one (so a curly apostrophe inside `"…"` is
            # content), else to the next quote of any kind. Never fails open: the second
            # alternative needs no closing quote at all.
            r"(?:(?P<quote>['\"‘’])"
            r"(?:(?=[^\n]{8})[A-Za-z0-9+/%._=\-](?:(?!(?P=quote))[^\n])+(?=(?P=quote))"
            r"|[A-Za-z0-9+/%._=\-][^'\"‘’\n]{7,})"
            # Unquoted, a cookie header carries `name=value` -- and the value may itself be
            # quoted: `Set-Cookie: JSESSIONID="…"`. A quoted run is one unit of the value, so the
            # header is consumed whole rather than stopping at the `=` before the secret.
            # The length floor is a lookahead over characters, not a count of units -- a quoted
            # run is one unit, and `sid='abc/def+ghi='` is five of them.
            r"|(?!['\"‘’])(?=[^\s;,]{8})(?:[^\s'\"‘’;,]|\"[^\"\n]*\"|'[^'\n]*')+)"
            r"(?P<close>['\"‘’]?)",
            re.I,
        ),
    ),
    # The Initiator ID: `ekocsp.CellNumber`, an Indian mobile number, labelled as it appears in
    # the credential mail.
    #
    # **Labelled only, deliberately.**  A bare ten-digit rule would redact every order id, amount,
    # timestamp and reference number in the support corpus, which is most of what makes a support
    # reply searchable -- and the corpus is the thing being protected, so destroying it to protect
    # it is not a trade worth making.  The unlabelled mentions that this misses ("my initiator id
    # is 6000005341" in a developer's reply, or the number on its own two lines later) are caught
    # by literal registration instead: corpus ingest runs two passes, the first collecting every
    # Initiator ID from the credential mails that label them, the second scrubbing with the
    # accumulated set.  That is the right division of labour -- shape for the labelled case,
    # literals for the rest.
    #
    # Calibration, recorded because it is what stops this growing: a missed User Key is a security
    # incident, a missed Initiator ID is a privacy problem.  Both are scrubbed; neither justifies
    # contorting the design further than this.
    #
    # `mobile_number:` is in the alternation because the credential template embeds the same value
    # in an example URL -- `/v1/customers/mobile_number:<id>/balance` -- which is where it appears
    # in mails whose "Initiator ID" line was typed with a different label.
    # The separator is `[=:]` OR whitespace, and the whitespace alternative is load-bearing. Our
    # own support replies write it unpunctuated -- "Confirm you are sending initiator_id
    # 9876501234" -- and a colon-only rule sails straight past that. Found by the end-to-end
    # fixture in test_corpus_parse.py, not by inspection.
    #
    # The looser separator does mean `initiator_id 12` in prose redacts the 12; the value pattern
    # requires 10-15 digits, so in practice that needs a number already the shape of a mobile.
    # Over-redacting a coincidence is the cheap error here.
    # **The label may carry its own closing quote, and omitting that leaked 9 live values.**
    # In a JSON body the key is quoted, so the real text is `"initiator_id": "9000041965"` -- the
    # character after the label is `"`, not the separator. The old label group allowed only
    # `\s*(?:[=:]\s*)?`, so matching stopped at the quote, `(?P<quote>)` consumed it, and the value
    # group then faced `:` instead of a digit and failed. Every unit test used the unquoted prose
    # form and stayed green; found by scanning the corpus, exactly as the audit tool exists to do.
    # `["']?` before the separator is the whole fix.
    #
    # **Then a hyphen separator leaked six more, and the harvest pass could not save them.**
    # `Please use this initiator_id - 9000002965` is a mail *we sent*, so pass one should have
    # harvested the value and registered it as a literal -- the second layer that exists for
    # exactly the prose forms this pattern misses. But the harvest reads through this same
    # pattern, so a separator it does not know is a value that never gets registered, and both
    # layers fail on the same character. That coupling is the lesson: widening the pattern is
    # not only about what this regex catches, it is about what the literal layer ever learns.
    # `-` in the separator class and `[\s_-]*` in the label take the residual to zero across
    # every leaked context in the corpus, and the 23 additional corpus-wide matches it creates
    # are all real mobiles (`Mobile Number - 8000011125`), not coincidences.
    # `(?:is\s+)?` for `initiator id is <n>`, which is how partners write it in prose.
    (
        "initiator_id",
        re.compile(
            r"(?P<label>(?:initiator[\s_-]*id|mobile[\s_-]*number|initiator[\s_-]*number)"
            r"[\"']?\s*(?:is\s+)?(?:[=:-]\s*)?)"
            r"(?P<quote>['\"]?)(?P<value>\+?\d[\d\s-]{8,14}\d)(?P=quote)",
            re.I,
        ),
    ),
    # -- credentials that arrive in PASTED REQUESTS, not in our own credential mail ------------
    #
    # The three values Phase 1 issues (User Key, Authenticator Key, Initiator ID) were the whole
    # threat model, and they were the wrong one. Developers paste entire curl commands and code
    # into support mail, and those carry live secrets of kinds this pipeline never issues. Found
    # by surveying a real corpus rather than by reasoning about it:
    #
    #     secret-key header  2657    Eko's own request signature
    #     JWT / Bearer         42
    #     api_key               4
    #     AWS session token     2
    #     PEM private key       2    somebody pasted a private key into an email
    #
    # A PEM block is the one that should be alarming. Nothing about our own credentials would
    # have led anyone to write a rule for it.
    #
    # `secret-key` is base64, so no hex rule reaches it. Labelled, because a bare base64 rule
    # matches 16,000 innocent things in this corpus -- image data, encoded URL parameters,
    # tracking pixels -- and redacting those would empty the corpus of the text it exists for.
    # **`developer_key` and `user_key` are in this list, and their absence was incident number
    # eight.** The reasoning that left them out was that Phase 1 *issues* those two, so the 32-hex
    # `user_key` shape rule above already covers them. It does not: a partner pastes a curl with a
    # key they typed by hand, and 9 distinct live Developer Keys reached the corpus at lengths
    # 22-31 -- under the 32 threshold, straight through, 59 occurrences across 37 files.
    #
    # Two of them are worse than the count suggests: `becbbce…8adf` (26) and `ecbbce…0567` (31)
    # are overlapping fragments of the SAME key from different threads, and together they
    # reconstruct it exactly. Length is not a safety property.
    #
    # `bin/corpus_audit.py` reported PASS throughout, because its rule was also 32-hex -- the
    # third instance of two authors writing the same blind spot independently, after
    # `LABELLED_INITIATOR`'s quote and its hyphen. **The audit's rule is deliberately NOT a copy of
    # this one**, for exactly that reason.
    #
    # `["']?` before the separator, and that is not decoration either: partners paste JSON as
    # often as curl, and in `"developer_key":"becbbce…"` the character after the label is the
    # key's own closing quote. Without it the match stops there. Same fix, same reason, as
    # `initiator_id` above.
    #
    # No length floor tied to hex, and no hex-only class: one leaked value ends `…dfgdfg`, which
    # is a mistyped key and still a live one.
    (
        "request_signature",
        re.compile(
            r"(?P<label>(?:secret[-_ ]?key|developer[-_ ]?key|user[-_ ]?key"
            r"|x-amz-security-token|api[-_]?key|access[-_]?key"
            r"|auth[-_]?token)[\"']?\s*[:=]\s*)"
            # Two alternatives, and the second exists because of the short keys.
            #
            # 12+ of anything, as before. Then 8-11, but ONLY if it contains a digit -- which is
            # what separates `secret-key: 6b9S3r4CfQ` (a real 10-character key found in the corpus
            # after the first pass of this fix) from `"secret-key": secret_key` and
            # `secretKey = hash_hmac(...)`, which are variable names in a code sample a partner
            # pasted. Redacting those would damage the reply without protecting anything, and
            # `CLAUDE.md` is explicit that redacting the corpus into uselessness protects nothing.
            #
            # The 12+ branch is first and unconditional, so a long all-letter key is still caught.
            # **There is no `(?P=quote)` backreference here, and that is the fix.** It took four
            # failures in a row to earn, all of them the same failure.
            #
            # Requiring the closing quote to match means that any value the class cannot span
            # leaves the closing quote unreached -- so the match is ABANDONED and the key is not
            # partially redacted, it is not redacted at all. **A too-narrow value class fails
            # OPEN**, which is precisely backwards for a redactor. Every widening of the class just
            # moved the next unpredicted character one step away. The real shapes that got through,
            # each found only by re-scrubbing and re-auditing the live corpus:
            #
            #     "secretkey":\n"XcsUlfG…YlQ%3d"          URL-encoded: `%3d` is an escaped `=`
            #     "secret_key":"msrnz…\/XnuWfx…SLUVs="    JSON with escaped forward slashes
            #     "secret-key":"tKtUS…zP/ 6Tanbw…RA="     base64 line-wrapped, space mid-value
            #     'secret-key': 'g6QQ7ff...g3LdwXXX<U+2019>   closed by a CURLY apostrophe
            #
            # `_keep_label` only reads `label` and `quote`, never `value`, so the backreference was
            # buying nothing to begin with.
            #
            # Two branches instead, both ending the value on what actually terminates it:
            #
            # * **quoted** -- runs to the next quote of any kind, so internal spaces and escapes
            #   are swallowed rather than ending the match early;
            # * **unquoted** -- a bare header value, which whitespace does terminate.
            #
            # The digit requirement on the 8-11 branch is what still separates
            # `secret-key: 6b9S3r4CfQ` (a real 10-character key) from `"secret-key": secret_key`,
            # `secretKey = hash_hmac(…)` and `developer_key: XXXXXXXXX` -- pasted code and
            # placeholders, where redacting would damage the reply and protect nothing.
            # `close` is optional and is what makes this IDEMPOTENT. Dropping the backreference
            # meant the match no longer consumed the closing quote, while `_keep_label` still
            # emitted one -- so every scrub appended another: `'***REDACTED***'` became
            # `'***REDACTED***''` became `'***REDACTED***'''`. Four re-scrubs in one afternoon put
            # that into 486 messages before a reparse diff surfaced it.
            #
            # Optional, not required, because a REQUIRED closing quote is the fail-open trap this
            # pattern was just rewritten to escape. Consume it when it is there, echo back exactly
            # what was consumed, and add nothing when it is not.
            # **The quoted value must START with a credential character.** Allowing spaces inside
            # it is what catches line-wrapped base64 -- and with no anchor it also let an ALREADY
            # EMPTY value swallow everything up to the next quote:
            #
            #     --header 'developer_key: ' \ --header 'secret-key: '
            #                              ^^^^^^^^^^^^^ eaten as a "value"
            #
            # That is over-redaction, not a leak, and it damaged 95 rows before a `--plan` rescrub
            # that refused to reach a fixed point surfaced it. `[A-Za-z0-9+/]` is how base64 and
            # hex begin; a space or a backslash is how the gap between two headers begins.
            r"(?:"
            r"(?P<quote>['\"‘’])"
            r"(?:[A-Za-z0-9+/][^'\"‘’\n]{11,}"
            r"|(?=[^'\"‘’\n]*\d)[A-Za-z0-9+/][^'\"‘’\n]{7,})"
            r"|(?:[^\s'\"‘’]{12,}|(?=[^\s'\"‘’]*\d)[^\s'\"‘’]{8,})"
            r")(?P<close>['\"‘’]?)",
            re.I,
        ),
    ),
    # JWTs are self-identifying: three base64url segments after an `eyJ` header. Safe to match on
    # shape alone -- nothing else looks like this.
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_\-]{6,}\.[A-Za-z0-9_\-]{6,}\.[A-Za-z0-9_\-]+")),
    (
        "bearer_token",
        re.compile(
            r"(?P<label>(?:authorization\s*:\s*)?bearer\s+)(?P<quote>)(?P<value>[A-Za-z0-9._\-]{12,})(?P=quote)",
            re.I,
        ),
    ),
    # A PEM block, header to footer. DOTALL because the body is many lines, non-greedy so two
    # keys in one message do not merge into one match with the text between them swallowed.
    (
        "pem_block",
        re.compile(
            r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
            re.S,
        ),
    ),
    # password=… / passwd: … / -p'…' in anything command-shaped.  Keeps the label, kills the value.
    #
    # The `-p` alternative is guarded by a lookbehind, and that guard is load-bearing: without it,
    # `-p` matches inside ordinary hyphenated words and quietly corrupts unrelated text.  It was
    # rewriting the PatternFly class `pf-m-primary` to `pf-m-p***REDACTED***` in captured 3scale
    # DOM -- silently changing the very fixtures the Page Objects are built from.  A `-p` flag is
    # only a flag at the start of a token.
    #
    # Quoted values used to fail OPEN, through the same `(?P=quote)` backreference as
    # `session_id` above: `password="hunter two pass"` (a space), `password='p@ss&word123'` (an
    # `&`) and `passwd: "abc|def"` (a `|`) all went out verbatim. The unquoted class excludes
    # `&;|` because they end a shell word; inside quotes they are just characters. So: a quoted
    # branch that runs to the next quote, an unquoted branch that stops where the shell would,
    # and `["']?` before the separator so the JSON `"password": "…"` is a label at all.
    (
        "password_assignment",
        re.compile(
            r"(?P<label>(?:password|passwd|pwd)[\"']?\s*[=:]\s*|(?<![\w-])-p(?=\S))"
            r"(?:(?P<quote>['\"‘’])"
            r"(?:[^\s'\"‘’\\](?:(?!(?P=quote))[^\n]){2,}(?=(?P=quote))"
            r"|[^\s'\"‘’\\][^'\"‘’\n]{2,})"
            r"|[^\s'\"‘’&;|]{3,})"
            r"(?P<close>['\"‘’]?)",
            re.I,
        ),
    ),
    # The END CUSTOMER's mobile -- the walk-in customer at a partner's agent shop, not a partner
    # and not us. Third-party PII, and the fourth instance of the one mistake `corpus_audit.py`
    # already records: *the pattern describes the tidy form and real mail is not tidy.* The other
    # three were the separator, the closing quote and the hyphen. This one is the **label
    # vocabulary** -- `initiator_id` above knows `mobile_number`, and the DMT and AePS APIs field
    # the customer under `customer_id` and plain `mobile`, which it had never been shown.
    #
    # Found 2026-08-13 while checking what redaction does to the reference guides: the DMT guide's
    # own sample request carries `customer_id=9155927131` and came through untouched. A scan then
    # found 221 distinct numbers across 414 corpus files.
    #
    # **A separate rule rather than three more alternatives in `initiator_id`, because the value
    # class has to be narrower and the name has to stay honest.** `initiator_id` accepts
    # `\+?\d[\d\s-]{8,14}\d`, which is right for a labelled partner number. It is wrong here:
    # measured over the live corpus, `customer_id` is a 10-digit mobile 277 times but also an
    # 8-digit user code 10 times, a 9-digit code 5 times and a 4-digit value 3 times. Those are
    # account and reference numbers -- the searchable content of a support reply -- and the module
    # docstring's rule applies, that destroying the corpus to protect it is not a trade worth
    # making. So this matches an Indian mobile and nothing else: leading 6-9, exactly ten digits,
    # not a slice of a longer run.
    (
        "customer_mobile",
        re.compile(
            r"(?P<label>(?:customer[\s_-]*id|customer[\s_-]*mobile(?:[\s_-]*number)?|mobile)"
            r"[\"']?\s*(?:is\s+)?(?:[=:-]\s*)?)"
            r"(?P<quote>['\"]?)(?P<value>(?<!\d)[6-9]\d{9}(?!\d))(?P=quote)",
            re.I,
        ),
    ),
    # The customer's AADHAAR NUMBER -- India's national identity number, and the most sensitive
    # value in this corpus by some distance. **There was no rule for it at all.** Found 2026-08-14
    # in the diff of a golden search result, sitting one field away from a mobile the pass above
    # had just cleaned: `{ "mobile": "***REDACTED***", "aadhar": "400000001744" }`.
    #
    # 175 distinct values across 537 files, submitted for DMT and AePS KYC and pasted into support
    # mail inside request bodies -- `&ifsc=SBIN0007515&aadhar=300000009586`, beside account
    # numbers. Nothing had ever matched them: the redactor grew around the three credentials Phase
    # 1 issues and then around what partners paste, and a customer's national ID is neither.
    #
    # `aadhar` is the spelling the API uses and by far the commonest here (802 of 875 occurrences);
    # `aadhaar` is the correct one. Both, plus the `_no`/`_number`/`_card` suffixes seen in the
    # corpus.
    #
    # **The value is 12 digits beginning 2-9**, which is UIDAI's own rule -- an Aadhaar number
    # never starts with 0 or 1. Narrow on purpose, for the reason the initiator rule gives: a bare
    # 12-digit rule would take amounts and reference numbers with it. Labelled only; an unlabelled
    # Aadhaar in prose is not reachable by shape without destroying the corpus around it.
    #
    # Note what this deliberately does NOT touch: the RSA-encrypted, base64-encoded `aadhar` field
    # the AePS guide requires. That is ciphertext, it is not 12 digits, and it does not match.
    (
        "aadhaar",
        re.compile(
            r"(?P<label>aadhaa?r(?:[\s_-]*(?:no|number|card))?"
            r"[\"']?\s*(?:is\s+)?(?:[=:-]\s*)?)"
            r"(?P<quote>['\"]?)(?P<value>(?<!\d)[2-9]\d{11}(?!\d))(?P=quote)",
            re.I,
        ),
    ),
)


class Redactor:
    """Holds the registered literals and applies both layers.

    Not thread-safe for *registration* -- registration happens once, at config load, before any
    worker exists.  ``scrub`` only reads, so concurrent scrubbing is fine.
    """

    def __init__(self) -> None:
        self._secrets: set[str] = set()
        #: Recomputed on registration so ``scrub`` never has to sort.  Longest first, so a secret
        #: that contains another ("hunter2!" vs "hunter2") cannot be left partially exposed.
        self._ordered: tuple[str, ...] = ()

    def register(self, value: str | None) -> None:
        """Register a literal secret.  Ignores ``None``, empty, and anything under MIN_LENGTH."""
        if value is None:
            return
        candidate = value.strip()
        if len(candidate) < MIN_LENGTH:
            return
        if candidate in self._secrets:
            return
        self._secrets.add(candidate)
        self._ordered = tuple(sorted(self._secrets, key=len, reverse=True))

    def register_all(self, values: object) -> None:
        """Register every string found in an iterable, skipping non-strings.

        A bare ``str`` is rejected rather than iterated: iterating it would register single
        characters, and MIN_LENGTH would then silently drop them all.
        """
        if isinstance(values, str) or not isinstance(values, Iterable):
            return
        for value in values:
            if isinstance(value, str):
                self.register(value)

    def registered_count(self) -> int:
        return len(self._secrets)

    def reset(self) -> None:
        """Drop all registrations.  For tests -- production registers once and never clears."""
        self._secrets.clear()
        self._ordered = ()

    def scrub(self, text: str) -> str:
        """Replace registered literals, then apply the shape patterns."""
        if not text:
            return text
        for secret in self._ordered:
            if secret in text:
                text = text.replace(secret, REDACTION_MARKER)
        for _name, pattern in PATTERNS:
            if pattern.groupindex:
                text = pattern.sub(_keep_label, text)
            else:
                text = pattern.sub(REDACTION_MARKER, text)
        return text

    def scrub_obj(self, obj: object) -> object:
        """Recursively scrub string values in dicts, lists, tuples, and sets.

        Keys are left alone: a key is a field name we chose, not user data, and mangling it
        would break log parsing for no gain.
        """
        if isinstance(obj, str):
            return self.scrub(obj)
        if isinstance(obj, dict):
            return {k: self.scrub_obj(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [self.scrub_obj(v) for v in obj]
        if isinstance(obj, tuple):
            return tuple(self.scrub_obj(v) for v in obj)
        if isinstance(obj, set):
            return {self.scrub_obj(v) for v in obj}
        return obj

    def scrub_file(self, path: Path) -> int:
        """Rewrite ``path`` in place with secrets scrubbed.  Returns replacements made.

        Returns ``-1`` and leaves the file untouched if it is not valid UTF-8 -- a Playwright
        trace zip, say.  The caller must treat ``-1`` as "delete this artifact", because
        shipping an unscrubbable artifact is the leak INV-3 exists to prevent.
        """
        try:
            original = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            return -1
        scrubbed = self.scrub(original)
        if scrubbed == original:
            return 0
        path.write_text(scrubbed, encoding="utf-8")
        return scrubbed.count(REDACTION_MARKER) - original.count(REDACTION_MARKER)


#: Looked up by name rather than by index so reordering ``PATTERNS`` cannot silently repoint it.
_INITIATOR_PATTERN: Final = next(p for name, p in PATTERNS if name == "initiator_id")


def harvest_initiator_ids(text: str) -> set[str]:
    """Every Initiator ID this text *labels*, in both raw and digits-only form.

    Pass one of corpus ingest calls this over the credential mails -- the only messages that
    reliably label the value -- and registers the result before pass two writes anything.  The
    two forms are both returned because registration matches literal bytes: a developer quoting
    ``+91 60000 05341`` back at us shares no substring with ``6000005341``, so registering only
    the normalised digits would miss exactly the reply this exists to scrub.

    Returns a set, so re-harvesting the same mail is free and the caller can union across a
    backfill without counting.
    """
    found: set[str] = set()
    for match in _INITIATOR_PATTERN.finditer(text):
        raw = match.group("value").strip()
        digits = re.sub(r"\D", "", raw)
        # A country code makes a second literal worth registering: the mail may carry `+916377…`
        # while the developer's reply carries the bare ten digits, or the reverse.
        found.add(raw)
        found.add(digits)
        if len(digits) > 10:
            found.add(digits[-10:])
    # MIN_LENGTH would drop these silently at registration; drop them here where it is visible.
    return {value for value in found if len(value) >= MIN_LENGTH}


def _keep_label(match: re.Match[str]) -> str:
    """Substitution for labelled patterns: keep ``password=``, redact what follows.

    Keeping the label matters for debugging -- "password=***REDACTED***" tells you the field was
    populated, which is a different bug from the field being absent.
    """
    groups = match.groupdict()
    label = match.group("label")
    quote = groups.get("quote") or ""
    # **Echo back what was actually consumed, not what was opened.** Patterns that end with a
    # `(?P=quote)` backreference have no `close` group and are symmetric by construction, so the
    # opening quote is the right thing to re-emit. `request_signature` deliberately has no
    # backreference -- requiring one made it fail open -- so it reports separately what it ate.
    #
    # Assuming symmetry there is not cosmetic: it appended a quote on every pass, so the scrub
    # stopped being idempotent and four re-runs left `'***REDACTED***'''` in 486 messages.
    # `.get` with a default, not `groups["close"] or quote`: an empty `close` means the source
    # had no closing quote, and falling back to `quote` there is the bug all over again.
    closing = groups.get("close", quote)
    return f"{label}{quote}{REDACTION_MARKER}{closing or ''}"


#: The process-wide instance.  ``config.load()`` populates it; everything else only reads.
REDACTOR = Redactor()
