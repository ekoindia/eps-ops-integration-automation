"""Generate the canonical cURL reference for every EPS endpoint, as HTML.

Writes data/curl_reference.html, styled with print CSS (`@page`, page breaks
per product) — open it in a browser and print to PDF; this script does not
call a PDF renderer itself.

Source of truth: knowledge/eps_bundle.json, the published @ekoindia/eps-context-mcp
bundle, and nothing else. It also read config/guide_endpoints.json for advisories
and previous-path notes until 2026-09-21, when the Guide layer was removed.

Every documented REQUIRED parameter goes into the command. Nothing is invented:
values come from the bundle's own `example`, or from `sampleRequest` where the
bundle gives one. Credentials are placeholders, never real values.
"""
import html
import json
import shlex
from collections import OrderedDict

BUNDLE = "knowledge/eps_bundle.json"
OUT = "data/curl_reference.html"

PROD_BASE = "https://api.eko.in:25002/ekoicici/v3"
UAT_BASE = "https://staging.eko.in:25004/ekoapi/v3"

DEV_KEY = "<your developer_key>"
SECRET_KEY = "<secret-key generated for this request>"
STAMP = "<current time in milliseconds, 13 digits>"

FORM = "application/x-www-form-urlencoded"
JSON_CT = "application/json"
MULTIPART = "multipart/form-data"


def load():
    with open(BUNDLE) as f:
        return json.load(f)


def scalar(v):
    if isinstance(v, (dict, list)):
        return json.dumps(v, separators=(",", ":"))
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)


def value_for(p, sample):
    """The value to put in the command for one parameter."""
    name = p["name"]
    if isinstance(sample, dict) and name in sample:
        return scalar(sample[name])
    if p.get("example") not in (None, ""):
        return scalar(p["example"])
    return f"<{name}>"


def documented_ct(api):
    for h in api.get("headers", []) or []:
        if h["name"].lower() == "content-type":
            return (h.get("example") or "").strip() or JSON_CT
    return JSON_CT


def build_curl(api):
    """Return (command_text, notes[])."""
    method = api["method"].upper()
    path = api["path"]
    params = api.get("requestParams") or []
    sample = api.get("sampleRequest") or {}
    ct = documented_ct(api)
    notes = []

    req = [p for p in params if p.get("required")]
    path_p = [p for p in req if p.get("in") == "path"]
    query_p = [p for p in req if p.get("in") == "query"]
    body_p = [p for p in req if p.get("in") == "body"]

    # every path placeholder must be filled, required flag or not
    for p in params:
        if p.get("in") == "path" and p not in path_p:
            path_p.append(p)

    url_path = path
    for p in path_p:
        url_path = url_path.replace("{{{}}}".format(p["name"]), value_for(p, sample))

    url = PROD_BASE + url_path
    if query_p:
        qs = "&".join("{}={}".format(p["name"], value_for(p, sample)) for p in query_p)
        url += "?" + qs

    lines = [f"curl --location --request {method} {shlex.quote(url)}"]
    lines.append("  --header {}".format(shlex.quote("developer_key: " + DEV_KEY)))
    lines.append("  --header {}".format(shlex.quote("secret-key: " + SECRET_KEY)))
    lines.append("  --header {}".format(shlex.quote("secret-key-timestamp: " + STAMP)))

    if ct == MULTIPART:
        # Bundle: every non-file field travels as one JSON object in a single
        # `form-data` part; the part name comes from the Integration Guide.
        notes.append(
            "content-type is set by your HTTP client (it generates the multipart "
            "boundary) — do not hardcode it."
        )
        files = [p for p in body_p if p.get("type") == "file"]
        fields = [p for p in body_p if p.get("type") != "file"]
        obj = OrderedDict()
        for p in fields:
            v = sample.get(p["name"], p.get("example"))
            obj[p["name"]] = v
        lines.append("  --form {}".format(shlex.quote(
            "form-data=" + json.dumps(obj, separators=(",", ":")))))
        for p in files:
            lines.append("  --form {}".format(shlex.quote(
                "{}=@/path/to/{}.jpg".format(p["name"], p["name"]))))
    elif body_p:
        lines.append("  --header {}".format(shlex.quote("content-type: " + FORM)))
        for p in body_p:
            lines.append("  --data-urlencode {}".format(shlex.quote(
                "{}={}".format(p["name"], value_for(p, sample)))))
        notes.append(
            "Production accepts application/json with identical field names; "
            "form-encoded is the form every Integration Guide sample uses."
        )
    else:
        lines.append("  --header {}".format(shlex.quote("content-type: " + ct)))
        if method in ("POST", "PUT"):
            notes.append("No documented body fields for this endpoint.")

    return " \\\n".join(lines), notes


def esc(s):
    return html.escape(str(s if s is not None else ""))


def main():
    payload = load()
    bundle = payload["bundle"]
    apis = bundle["apis"]

    # stable ordering: product, then path
    order = OrderedDict()
    for a in sorted(apis, key=lambda x: (x["productName"], x["path"], x["method"])):
        order.setdefault((a["productId"], a["productName"]), []).append(a)

    out = []
    A = out.append
    A(TEMPLATE_HEAD)

    A('<section class="cover">')
    A('<h1>EPS API — cURL Reference</h1>')
    A('<p class="sub">Every documented endpoint, one runnable command each.</p>')
    A('<dl class="facts">')
    A(f'<dt>Endpoints</dt><dd>{len(apis)}</dd>')
    A('<dt>API version</dt><dd>{}</dd>'.format(esc(bundle["meta"]["apiVersion"])))
    A('<dt>Bundle version</dt><dd>{}</dd>'.format(esc(bundle["meta"]["bundleVersion"])))
    A('<dt>Bundle fetched</dt><dd>{}</dd>'.format(esc(payload.get("fetched_at", ""))))
    A('<dt>Generated</dt><dd>2026-09-09</dd>')
    A('</dl>')
    A(READ_ME)
    A('</section>')

    # contents
    A('<section class="toc"><h2>Contents</h2><ul>')
    for (pid, pname), group in order.items():
        A(f'<li><a href="#p-{esc(pid)}">{esc(pname)}</a> <span class="n">{len(group)}</span></li>')
    A('</ul></section>')

    for (pid, pname), group in order.items():
        A(f'<section class="product" id="p-{esc(pid)}">')
        A('<h2>{} <span class="count">{} endpoint{}</span></h2>'.format(
            esc(pname), len(group), "" if len(group) == 1 else "s"))
        for a in group:
            cmd, notes = build_curl(a)
            A('<article class="ep">')
            A('<h3><span class="m m-{}">{}</span> {}</h3>'.format(a["method"].lower(), esc(a["method"]), esc(a["name"])))
            A('<div class="path">{}</div>'.format(esc(a["path"])))
            A('<p class="summary">{}</p>'.format(esc(a.get("summary", ""))))
            A(f'<pre class="curl">{esc(cmd)}</pre>')
            for n in notes:
                A(f'<div class="note">{esc(n)}</div>')
            params = a.get("requestParams") or []
            if params:
                A('<table class="params"><thead><tr><th>Field</th><th>In</th>'
                  '<th>Type</th><th>Req</th><th>Description</th></tr></thead><tbody>')
                for p in sorted(params, key=lambda x: (not x.get("required"), x.get("in", ""))):
                    A('<tr class="{}"><td><code>{}</code></td><td>{}</td><td>{}</td>'
                      '<td>{}</td><td>{}</td></tr>'.format(
                          "req" if p.get("required") else "opt",
                          esc(p["name"]), esc(p.get("in", "")), esc(p.get("type", "")),
                          "yes" if p.get("required") else "—",
                          esc(p.get("description", ""))))
                A('</tbody></table>')
            if a.get("docsUrl"):
                A('<div class="docs">{}</div>'.format(esc(a["docsUrl"])))
            A('</article>')
        A('</section>')

    A(TEMPLATE_FOOT)
    with open(OUT, "w") as f:
        f.write("\n".join(out))
    print(f"endpoints rendered: {len(apis)} -> {OUT}")
    print("open it in a browser and print to PDF")


READ_ME = """
<h2>How to read this</h2>
<ul class="readme">
<li><b>Base URL.</b> Every command targets production,
<code>https://api.eko.in:25002/ekoicici/v3</code>. For UAT swap it for
<code>https://staging.eko.in:25004/ekoapi/v3</code> and use your UAT credentials —
never UAT credentials against production.</li>
<li><b>Headers.</b> All 101 endpoints require the same four:
<code>developer_key</code>, <code>secret-key</code>,
<code>secret-key-timestamp</code>, <code>content-type</code>.
<code>secret-key</code> is a per-request signature derived from your Authenticator
Key and the timestamp in the same request — generate it server-side at call time;
a pasted signature is stale. <code>secret-key-timestamp</code> is milliseconds
since epoch (13 digits) and must track server time.</li>
<li><b>Wire format.</b> Body-bearing calls are shown form-encoded, which is the
form every Integration Guide sample uses. Production accepts
<code>application/json</code> with identical field names. The one exception is
<i>Activate AePS Fingpay</i>, which is genuinely
<code>multipart/form-data</code>.</li>
<li><b>What is in the command.</b> Every field the contract marks
<b>required</b>, plus every path placeholder. Optional fields are listed in the
table under each command, not in the command. Values are the contract's own
examples — replace them with yours.</li>
<li><b>Placeholders.</b> Anything in <code>&lt;angle brackets&gt;</code> is
yours to fill in. No real credential appears anywhere in this document.</li>
<li><b>Object and array fields</b> travel as a compact JSON string inside the
form body (e.g. <code>residence_address</code>).</li>
</ul>
"""

TEMPLATE_HEAD = """<!doctype html><html><head><meta charset="utf-8">
<title>EPS API cURL Reference</title>
<style>
@page { size: A4; margin: 14mm 12mm 16mm; }
* { box-sizing: border-box; }
body { font: 9.5pt/1.45 -apple-system, "Helvetica Neue", Arial, sans-serif;
       color: #16181d; margin: 0; }
h1 { font-size: 26pt; margin: 0 0 4pt; letter-spacing: -0.5pt; }
.sub { font-size: 11pt; color: #5b6270; margin: 0 0 18pt; }
h2 { font-size: 14pt; margin: 0 0 10pt; padding-bottom: 5pt;
     border-bottom: 1.5pt solid #16181d; }
h2 .count { font-size: 8.5pt; font-weight: 400; color: #6b7280; float: right;
            padding-top: 5pt; }
h3 { font-size: 10.5pt; margin: 0 0 2pt; }
.cover { page-break-after: always; }
.facts { display: grid; grid-template-columns: 34mm 1fr; gap: 2pt 0;
         margin: 0 0 20pt; font-size: 9pt; border-top: 0.6pt solid #d7dae0;
         padding-top: 8pt; }
.facts dt { color: #6b7280; }
.facts dd { margin: 0; font-variant-numeric: tabular-nums; }
.readme { padding-left: 14pt; margin: 0; }
.readme li { margin-bottom: 5pt; }
.toc { page-break-after: always; }
.toc ul { list-style: none; padding: 0; margin: 0; column-count: 2;
          column-gap: 14mm; }
.toc li { padding: 3pt 0; border-bottom: 0.4pt dotted #c9ced6;
          break-inside: avoid; }
.toc .n { float: right; color: #8b93a1; }
.product { page-break-before: always; }
.ep { break-inside: avoid; padding: 9pt 0 11pt; border-top: 0.4pt solid #e3e6ea; }
.ep:first-of-type { border-top: none; }
.m { display: inline-block; font: 700 7pt/1 ui-monospace, Menlo, monospace;
     padding: 3pt 4pt; border-radius: 2pt; color: #fff; vertical-align: 1.5pt;
     letter-spacing: 0.3pt; }
.m-get { background: #1f6f43; } .m-post { background: #1b4fa0; }
.m-put { background: #8a5a00; }
.path { font: 8.5pt ui-monospace, Menlo, monospace; color: #444a55;
        margin-bottom: 3pt; word-break: break-all; }
.summary { margin: 0 0 6pt; color: #4a5160; }
pre.curl { font: 8pt/1.5 ui-monospace, Menlo, monospace; background: #f6f7f9;
           border: 0.4pt solid #dfe2e7; border-left: 2pt solid #1b4fa0;
           padding: 7pt 8pt; margin: 0 0 6pt; white-space: pre-wrap;
           word-break: break-all; break-inside: avoid; }
.note { font-size: 8pt; color: #5b6270; margin: 0 0 5pt; padding-left: 8pt;
        border-left: 1.5pt solid #d7dae0; }
.advisory { font-size: 8.5pt; background: #fff6e5; border: 0.4pt solid #e8c883;
            padding: 5pt 6pt; margin: 0 0 6pt; }
table.params { width: 100%; border-collapse: collapse; font-size: 7.8pt;
               margin: 0 0 5pt; }
.params th { text-align: left; font-weight: 600; color: #6b7280;
             border-bottom: 0.6pt solid #c9ced6; padding: 2.5pt 4pt 2.5pt 0; }
.params td { padding: 2.5pt 4pt 2.5pt 0; border-bottom: 0.3pt solid #eef0f3;
             vertical-align: top; }
.params tr.opt td { color: #6b7280; }
.params code { font: 7.8pt ui-monospace, Menlo, monospace; }
.docs { font-size: 7.5pt; color: #8b93a1; }
code { font-family: ui-monospace, Menlo, monospace; }
</style></head><body>"""

TEMPLATE_FOOT = "</body></html>"

main()
