"""Parse a cURL command into a request.

Uses a real shell tokeniser rather than regexes. Partners paste cURL with line
continuations, mixed quoting, and JSON bodies full of the same quote characters
the shell uses -- a regex gets those wrong in ways that are quiet and wrong
rather than loud and wrong.
"""

from __future__ import annotations

import json
import re
import shlex
import urllib.parse
from dataclasses import dataclass, field
from typing import Any

#: Matches the start of a request command anywhere in a block of text. The
#: opening word is captured, because the match is IGNORECASE and the caller
#: needs the offset of the real token: a screenshot OCR'd from Insomnia or
#: Postman spells it ``cURL``, and re-searching for a lowercase literal raised
#: ValueError and killed the whole run.
#:
#: ``postman request`` is admitted because a real thread arrived written that
#: way -- ``postman request POST ' <url> ' \`` with ``--header`` and ``--body``
#: parts underneath. It did not parse, so the request came from OCR of the
#: attached screenshots instead, which were a *different* call: the drafted
#: reply carried a stranger's `pan_number` and the wrong HTTP method.
CURL_START = re.compile(
    r"(?:^|\n)\s*(?:\$\s*)?(curl|postman)\b",
    re.IGNORECASE,
)

_METHOD_FLAGS = {"-X", "--request"}
_HEADER_FLAGS = {"-H", "--header"}
#: ``--data-urlencode`` was missing, and it is the flag **every** form-encoded
#: sample in `docs/API_Integration_Guide.txt` uses -- all of AePS eKYC, the AePS
#: transactions, all of DMT and BBPS Pay Bill. It fell through to the
#: "valueless flag" branch, so each field was skipped and its `key=value` token
#: was then read as a bare positional. A partner copying Eko's own production
#: guide sent a command whose entire body was invisible: every documented field
#: reported as missing, and `initiator_id`/`user_code` reported as absent
#: credentials while sitting in the command we were answering.
#:
#: ``--body`` is Postman's spelling of the same thing.
_DATA_FLAGS = {
    "-d", "--data", "--data-raw", "--data-binary", "--data-ascii",
    "--data-urlencode", "--body",
}
_URL_FLAGS = {"--url"}
_GET_FLAGS = {"-G", "--get"}
#: Short flags curl lets a value follow with no space -- `-XPUT`, `-H'name: v'`
#: (shlex joins the quote onto the flag), `-d'{...}'`. Longest first is moot:
#: every one is two characters.
_ATTACHABLE_SHORT = ("-X", "-H", "-d", "-F")
#: Long flags a partner writes as `--request=PUT`. curl itself rejects that
#: spelling, but the partner's HTTP client or their hand-typed summary does not,
#: and the value is unambiguous.
_EQUALS_LONG = frozenset(
    {"--request", "--header", "--url", "--form", *(f for f in _DATA_FLAGS if f.startswith("--"))}
)
#: A bare token that is exactly an HTTP verb is the method, never the URL.
#: `postman request POST '<url>'` writes it that way, and so do partners typing
#: `curl POST '<url>'` -- where the verb used to be taken as the URL, which then
#: made the real URL a second positional and dropped it entirely.
_HTTP_VERBS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
#: Flags that take a value we do not care about, but must still consume so the
#: value is not mistaken for the URL.
_IGNORED_WITH_VALUE = {
    "-A", "--user-agent", "-e", "--referer", "-u", "--user", "-b", "--cookie",
    "-o", "--output", "--connect-timeout", "-m", "--max-time", "--retry",
    "-w", "--write-out", "--cacert", "--cert", "--key",
}

#: ``-F``/``--form`` **is** the body on the one endpoint the bundle documents as
#: multipart -- `PUT /admin/network/agent/{user_code}/aeps-fingpay/activate`,
#: whose `pan_card`, `aadhar_front` and `aadhar_back` are file parts.
#:
#: It sat in `_IGNORED_WITH_VALUE`, the bucket for a value that must be consumed
#: so it is not mistaken for the URL. Right for `--cacert`; for `--form` it
#: meant the value was eaten and nothing kept it. Fed a partner's real AePS
#: activation command, **fourteen documented fields reported missing** and
#: `initiator_id` reported as an absent credential while sitting in the `--form`
#: part of the command we were answering. Verbatim the `--data-urlencode`
#: failure this parser already records -- same sentence, different flag. It also
#: left `PAYLOAD.LOOKUP_ID` blind to the `state_id` and
#: `PAYLOAD.AADHAAR_ENCRYPTION` blind to the `aadhar`: the two rules with the
#: most to say about an activation, structurally silent on the one endpoint they
#: were written for.
_FORM_FLAGS = {"-F", "--form"}

#: The part name the Integration Guide gives the JSON half of that request:
#: `--form 'form-data={...};type=application/json'`. Its keys are the documented
#: fields, so they are merged into the body rather than stored under this name --
#: a rule asking for `initiator_id` must find `initiator_id`.
_JSON_PART_NAME = "form-data"


#: Hosts that serve documentation, never API traffic. Shared with the extractor,
#: and it lives *here* because the dependency runs this way: `extractor` imports
#: this module, not the reverse.
DOCUMENTATION_HOSTS = ("developers.eko.in", "eps.eko.in", "docs.eko.in")


def is_documentation_link(url: str) -> bool:
    lowered = url.lower()
    return any(f"://{host}" in lowered for host in DOCUMENTATION_HOSTS)


#: A scheme is required, not merely a dot. `postman request api.eko.in/...` is
#: not a shape anybody writes, while "Postman collection v2.1 attached" is -- and
#: a bare-host rule would read `v2.1` as a URL and hand back a parsed command.
_URL_SHAPE = re.compile(r"https?://\S", re.IGNORECASE)

#: `staging.eko.in:25004/...` -- curl's scheme-less form, plus the `{{base_url}}/`
#: and `$URL/` a Postman export or a shell script writes. A host or variable
#: followed by a port or a path, so a version string ("v2.1") or a word never
#: qualifies.
_SCHEMELESS_URL = re.compile(
    r"(?:[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+|localhost|\{\{\w+\}\}|\$\{?\w+\}?)(?::\d+)?/"
)


def _is_url(token: str) -> bool:
    """Whether this token opens with a real URL, padding tolerated.

    Partners quote a URL with spaces inside the quotes -- `' https://x '` -- and
    the URL branch already strips that, so the gate has to as well or it refuses
    the exact shape the branch below was written to accept.
    """
    text = token.strip()
    if not _URL_SHAPE.match(text):
        return False
    # A documentation link is never a request URL, and admitting one here
    # reopened the prose hole from the other side: "Postman
    # https://eps.eko.in/docs/pan-advanced shows the sample" parsed as a
    # structured command, and `_from_curl` emits at `P_STRUCTURED` -- the top
    # precision -- so that line beat a real cURL lower in the same body for the
    # `url` field. `_one_call_only` then read the partner's actual command as "a
    # different call" and set it aside, and the thread refused `multiple_calls`.
    # The loose prose scan already filters these hosts; this branch did not.
    return not is_documentation_link(text)


def _is_flag(token: str) -> bool:
    """A real option, not a stray hyphen or a dash used as punctuation."""
    return len(token) > 1 and token.startswith("-") and token[1] not in " \t"


#: A quoted URL whose closing quote arrived **percent-encoded**:
#: `curl --location ' https://api.eko.in:25002/...activate%27  \`. Some copy
#: path (a Postman snippet through a browser's URL bar) turns the closing `'`
#: into `%27`, so the quote never closes and shlex runs on into the next
#: `--header '`: on a live production ticket (2026-10-12) the URL became
#: `...%27 --header developer_key:`, the host stopped reading as production,
#: and the bot asked the partner for "the full request URL, including the host
#: and the port" -- which they had sent. Only a whole line of exactly that
#: shape is repaired: an opening quote, one URL and nothing else, the encoded
#: quote matching the opening one, then at most a continuation backslash.
_ENCODED_CLOSING_QUOTE = re.compile(
    r"""(?P<quote>['"])(?P<url>\s*https?://[^\s'"]+?)(?P<encoded>%27|%22)(?P<tail>\s*\\?)$""",
    re.IGNORECASE,
)


def _close_encoded_quote(line: str) -> str:
    match = _ENCODED_CLOSING_QUOTE.search(line)
    if match is None:
        return line
    closes = {"'": "%27", '"': "%22"}[match["quote"]]
    if match["encoded"].lower() != closes:
        return line
    head = line[: match.start()]
    return f"{head}{match['quote']}{match['url']}{match['quote']}{match['tail']}"


@dataclass
class ParsedCurl:
    url: str | None = None
    method: str | None = None
    headers: dict[str, str] = field(default_factory=dict)
    body: dict[str, Any] = field(default_factory=dict)
    raw_body: str | None = None
    body_is_json: bool = False
    #: The body arrived as `--form` parts. Read by the cURL renderer: without it
    #: the *original* command -- captioned "as the partner sent it" -- printed a
    #: `--data '{...}'` body they never sent, and with two commands in the mail
    #: it re-serialised the parsed fields and put their local file paths inside a
    #: JSON document.
    body_is_multipart: bool = False


def find_curl_blocks(text: str) -> list[str]:
    """Every curl command in a block of text, in order of appearance."""
    return [block for _start, _end, block in find_curl_spans(text)]


def find_curl_spans(text: str) -> list[tuple[int, int, str]]:
    """The same commands, each as ``(start, end, block)`` in `text`.

    The offset is what lets the caller read the sentence *above* a command. Two
    commands in one message body are two different calls, and on the ticket
    this was written for the partner labelled them: "This one works:" above the
    first and "This one always fails:" above the second.

    `end` is a **source** offset and cannot be recomputed as ``start +
    len(block)``: `_take_command` drops blank lines and rstrips each one, so on
    the double-spaced HTML mail this parser exists for the block is shorter than
    the region it came from. Callers used that sum, so the masking fell short by
    one character per removed blank line plus every stripped trailing space, and
    the tail of each command stayed visible to the looser scanners -- the exact
    re-read the masking was added to prevent. The same drift shifted the caption
    window into the previous command's tail, where a stray "fail" flips the
    working/failing label that decides which call is answered.
    """
    if not text:
        return []
    spans: list[tuple[int, int, str]] = []
    for match in CURL_START.finditer(text):
        start = match.start(1)
        block, consumed = _take_command(text[start:])
        spans.append((start, start + consumed, block))
    return spans


def _take_command(text: str) -> tuple[str, int]:
    """Consume lines until the command is complete.

    A blank line does **not** end it. Mail clients that render HTML to text put
    a blank line after every ``<div>``, so a pasted cURL arrives double-spaced
    and stopping at the first gap captures only ``curl --location '...' \\``.
    That is how a real ticket lost its headers and its entire request body.

    The command is finished when the last line carries no continuation
    backslash *and* every quote is closed -- which is what actually delimits a
    shell command, blank lines being irrelevant to it.
    """
    lines: list[str] = []
    consumed = 0
    # `keepends` so the count is in *source* characters: the caller masks the
    # region this walked over, and the joined result is not the same length.
    for line in text.splitlines(keepends=True):
        stripped = _close_encoded_quote(line.rstrip())
        if not stripped:
            if lines and _is_complete(lines):
                break
            consumed += len(line)
            continue
        lines.append(stripped)
        consumed += len(line)
        if _is_complete(lines):
            break
    return "\n".join(lines), consumed


def _is_complete(lines: list[str]) -> bool:
    if lines[-1].endswith("\\"):
        return False
    return _quotes_balanced("\n".join(lines))


def _quotes_balanced(text: str) -> bool:
    try:
        shlex.split(text.replace("\\\n", " "), posix=True)
    except ValueError:
        return False
    return True


def parse_curl(command: str) -> ParsedCurl | None:
    """Parse one cURL command, or ``None`` if it is not parseable."""
    if not command:
        return None
    joined = command.replace("\\\n", " ").replace("\\\r\n", " ")
    try:
        tokens = shlex.split(joined, posix=True)
    except ValueError:
        return None
    # Must actually *be* a request command. Merely containing the word "curl"
    # is not enough -- prose like "not a curl command" would otherwise parse,
    # and its first word would be taken for a URL.
    if not tokens:
        return None
    opener = tokens[0].lower()
    if opener == "curl":
        tokens = tokens[1:]
        # The same first-token test as `postman`, and for the same reason. "A
        # line beginning `curl` is almost always a command" was not true enough:
        # "Curl request is below:" parsed with `url="request"` at `P_STRUCTURED`,
        # won the URL, and set the real command underneath aside as "a different
        # call"; "Curl we're using:" opened a quote that swallowed the command
        # into one garbage URL. A command's first argument is a flag, a verb or
        # an address -- scheme-less too, since curl accepts `host:port/path`.
        if not tokens or not (
            tokens[0].upper() in _HTTP_VERBS
            or _is_flag(tokens[0])
            or _is_url(tokens[0])
            or _SCHEMELESS_URL.match(tokens[0].strip())
        ):
            return None
    elif opener == "postman":
        # `postman request POST '<url>'`. The word "request" is optional so the
        # shorter `postman POST '<url>'` reads too.
        tokens = tokens[1:]
        if tokens and tokens[0].lower() == "request":
            tokens = tokens[1:]
        # Stricter than the `curl` branch, deliberately. A line beginning
        # "Postman collection is attached" is an ordinary English sentence,
        # while a line beginning `curl` is almost always a command -- and
        # without this, that sentence parsed with `url="collection"`.
        #
        # The test is on the **first** token only. An `any(...)` scan over the
        # whole line was satisfied by a bare hyphen, so "Postman collection -
        # attached for reference" parsed to `url="collection"` -- emitted at
        # `P_STRUCTURED`, which outranks everything, so a prose line above a
        # real cURL in the same body won the URL outright. A command announces
        # itself in its first word; prose does not.
        # A URL-shaped first token counts too. `postman request '<url>'` with no
        # verb is how a UI transcription of a GET arrives, and requiring a verb
        # threw the whole command away: two of the seven commands in one live
        # attachment were lost this way, both GETs, and their responses then
        # merged into whichever call did parse.
        #
        # This does not reopen the prose hole the gate exists for. A command's
        # first argument is a scheme-and-host; an English sentence's first word
        # is not, and "Postman collection is attached" fails all three tests.
        if not tokens or not (
            tokens[0].upper() in _HTTP_VERBS or _is_flag(tokens[0]) or _is_url(tokens[0])
        ):
            return None
    else:
        return None

    parsed = ParsedCurl()
    # Repeated data flags accumulate, exactly as curl concatenates them. They
    # used to overwrite, so `--data-urlencode` x7 -- the Guide's own shape --
    # would have kept only the last field even once the flag was recognised.
    chunks: list[tuple[str, str]] = []
    # `-G`/`--get`: curl sends the data as a GET query string instead of a body.
    as_query = False
    index = 0
    tokens = [part for token in tokens for part in _split_attached(token)]
    while index < len(tokens):
        token = tokens[index]
        if token in _GET_FLAGS:
            as_query = True
            index += 1
        elif token in _METHOD_FLAGS and index + 1 < len(tokens):
            parsed.method = tokens[index + 1].upper()
            index += 2
        elif token in _HEADER_FLAGS and index + 1 < len(tokens):
            _add_header(parsed, tokens[index + 1])
            index += 2
        elif (token in _DATA_FLAGS or token in _FORM_FLAGS) and index + 1 < len(tokens):
            chunks.append((token, tokens[index + 1]))
            index += 2
        elif token in _URL_FLAGS and index + 1 < len(tokens):
            parsed.url = tokens[index + 1].strip()
            index += 2
        elif token in _IGNORED_WITH_VALUE and index + 1 < len(tokens):
            index += 2
        elif token.startswith("-"):
            index += 1  # a valueless flag such as --location, -k, -s
        elif parsed.method is None and parsed.url is None and token.upper() in _HTTP_VERBS:
            parsed.method = token.upper()
            index += 1
        else:
            if parsed.url is None:
                # Partners often quote the URL with padding: '  https://x  '
                parsed.url = token.strip()
            index += 1

    if as_query and parsed.url and chunks and not any(f in _FORM_FLAGS for f, _raw in chunks):
        # `-G` moves every data flag into the URL, so the request has no body --
        # and without it a BBPS GET written `curl -G --data-urlencode ...` read as
        # a POST and drew a CONFIRMED `METHOD.MATCH` against a correct call. The
        # query is where the extractor already reads a GET's fields from.
        parsed.url = _append_query(parsed.url, chunks)
        chunks = []
        if parsed.method is None:
            parsed.method = "GET"
    _set_body(parsed, chunks)
    if parsed.method is None and any(flag in _FORM_FLAGS for flag, _raw in chunks):
        # curl's own behaviour: `-F` sends POST. Stated separately from the
        # `raw_body` rule below because a multipart body deliberately sets no
        # `raw_body` -- see `_set_body`.
        parsed.method = "POST"
    if parsed.method is None and parsed.raw_body is not None:
        # curl's own behaviour: a body implies POST unless told otherwise.
        parsed.method = "POST"
    elif parsed.method is None and opener == "curl":
        # The other half of the same rule, and it was missing. `curl` with no
        # `-X` and no body sends **GET** -- that is not an inference about what
        # the partner meant, it is what the command in front of us does.
        #
        # Leaving it `None` cost two faults in one reply on a live BBPS ticket:
        # `METHOD.MATCH` reported "the HTTP method used was not visible in what
        # was shared" about a command that states it perfectly well, and the
        # corrected cURL -- which defaults an absent method to POST -- was
        # written `--request POST` directly underneath our own instruction to
        # use GET. All of BBPS is GET, and every one of its sample commands is
        # written this way.
        #
        # `curl` only. `postman request '<url>'` is a transcription of a UI,
        # not a command with a documented default, so it keeps saying nothing.
        parsed.method = "GET"
    return parsed if (parsed.url or parsed.headers or parsed.raw_body) else None


def _split_attached(token: str) -> list[str]:
    """`-XPUT` as `-X PUT`, `--request=PUT` as `--request PUT`.

    Dropped whole, these cost a CONFIRMED false `METHOD.MATCH`: `-XPUT` fell to
    the valueless-flag branch, the body then implied POST, and the partner was
    told to use the method they had used. `-H'developer_key: ...'` lost the
    header and the reply asked for a credential sitting in the command.
    """
    if token[:2] in _ATTACHABLE_SHORT and len(token) > 2 and not token.startswith("--"):
        return [token[:2], token[2:]]
    name, equals, value = token.partition("=")
    if equals and name in _EQUALS_LONG:
        return [name, value]
    return [token]


def _append_query(url: str, chunks: list[tuple[str, str]]) -> str:
    """The data flags as curl's `-G` writes them: `&`-joined after a `?`.

    `--data-urlencode` values are encoded as curl encodes them, so a space in a
    name does not become a space inside the URL and a malformed-URL finding.
    """
    parts = []
    for flag, raw in chunks:
        if flag == "--data-urlencode":
            key, separator, value = raw.partition("=")
            parts.append(
                f"{key}={urllib.parse.quote(value, safe='')}" if separator
                else urllib.parse.quote(raw, safe="")
            )
        else:
            parts.append(raw)
    base, _hash, _fragment = url.partition("#")
    return base + ("&" if "?" in base else "?") + "&".join(parts)


def _add_header(parsed: ParsedCurl, raw: str) -> None:
    name, separator, value = raw.partition(":")
    if separator:
        parsed.headers[name.strip()] = value.strip()


#: The one data flag whose value is exactly one field. curl URL-encodes the
#: value it is given, so an ``&`` inside it is data rather than a separator --
#: unlike ``-d``/``--data``, where ``&`` separates fields and a single flag may
#: carry the whole body.
_ONE_FIELD_FLAGS = {"--data-urlencode", "--body"}


def _set_body(parsed: ParsedCurl, chunks: list[tuple[str, str]]) -> None:
    """Turn the collected data flags into a body.

    A single chunk may be a whole JSON document. Beyond that the flag decides
    how its value is read, and **the flag has to travel with the value**: they
    share one bucket, so splitting every chunk on its first ``=`` alone lost a
    field and corrupted its neighbour --
    ``-d 'initiator_id=99&user_code=123'`` became
    ``{"initiator_id": "99&user_code=123"}``, reporting `user_code` as an absent
    credential and `initiator_id` as a value the partner never sent.

    A ``--data-urlencode`` value is taken whole, which is what lets a ``piddata``
    PID block containing ``&`` survive intact.

    **A multipart body is handled apart, and sets no ``raw_body``.** The parts
    are not a single serialised document, and joining them with ``&`` would hand
    `_render_body` a `--data` string to print under *"the request as the partner
    sent it"* -- a body they never sent, which is the fault
    `NormalizedRequest.raw_body` has already caused twice.
    """
    if not chunks:
        return
    if any(flag in _FORM_FLAGS for flag, _raw in chunks):
        _set_multipart_body(parsed, chunks)
        return
    parsed.raw_body = "&".join(value for _flag, value in chunks)
    if len(chunks) == 1:
        flag, raw = chunks[0]
        try:
            decoded = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            pass
        else:
            if isinstance(decoded, dict):
                parsed.body = decoded
                parsed.body_is_json = True
                return
        parsed.body = (
            _one_field(raw) if flag in _ONE_FIELD_FLAGS else _parse_form_encoded(raw)
        )
        return

    fields: dict[str, Any] = {}
    for flag, raw in chunks:
        fields.update(_one_field(raw) if flag in _ONE_FIELD_FLAGS else _parse_form_encoded(raw))
    parsed.body = fields


def _set_multipart_body(parsed: ParsedCurl, chunks: list[tuple[str, str]]) -> None:
    """Every ``--form`` part as a body field, with the JSON part flattened.

    Three shapes, all from the Guide's own worked sample for the one multipart
    endpoint:

    - ``form-data={"initiator_id": ...}`` -- the documented fields. Merged, not
      nested: a rule asking for `initiator_id` has to find `initiator_id`, and
      `PAYLOAD.REQUIRED_FIELD` reads the body's own keys.
    - ``pan_card=@/path/to.png`` -- a file part. The value kept as written, so
      the field reads as *present*. Its content is not ours to invent, and the
      documented requirement is that the part exists.
    - ``name=value`` -- an ordinary part.

    A ``;type=application/json`` suffix on the JSON part is stripped: it is
    curl's per-part content-type, not data. Anything else after the first ``=``
    is taken whole, because a part value may itself contain one.
    """
    parsed.body_is_multipart = True
    fields: dict[str, Any] = {}
    for flag, raw in chunks:
        if flag not in _FORM_FLAGS:
            # A command mixing `-d` with `-F` is not a shape curl accepts, but
            # a partner may still paste one. Reading the non-form chunk as an
            # ordinary field loses nothing and invents nothing.
            fields.update(
                _one_field(raw) if flag in _ONE_FIELD_FLAGS else _parse_form_encoded(raw)
            )
            continue
        name, separator, value = raw.partition("=")
        name = name.strip()
        if not separator or not name:
            continue
        if name == _JSON_PART_NAME:
            payload, _semicolon, _params = value.partition(";type=")
            try:
                decoded = json.loads(payload.strip())
            except (json.JSONDecodeError, TypeError):
                decoded = None
            if isinstance(decoded, dict):
                fields.update(decoded)
                continue
        fields[name] = value.strip()
    parsed.body = fields


def _one_field(raw: str) -> dict[str, Any]:
    """``key=value`` as a single field, with the value taken verbatim."""
    key, separator, value = raw.partition("=")
    if not separator or not key.strip():
        return {}
    return {key.strip(): value.strip()}


def _parse_form_encoded(raw: str) -> dict[str, Any]:
    if "=" not in raw or "\n" in raw:
        return {}
    fields: dict[str, Any] = {}
    for pair in raw.split("&"):
        key, separator, value = pair.partition("=")
        if separator and key.strip():
            fields[key.strip()] = value.strip()
    return fields
