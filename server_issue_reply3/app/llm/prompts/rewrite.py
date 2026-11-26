"""The one prompt this system sends.

Single consolidated call per thread: the Claude Code CLI has no cross-invocation
prompt caching, so N small calls cost N full prompt re-sends.
"""

from __future__ import annotations

import json
from typing import Any

INSTRUCTION = """\
You are editing a support email that has already been written and fact-checked.

Rewrite it so it reads like the support team's own voice, following the format
profile below. Improve clarity, flow and tone only.

Absolute constraints:
- Do NOT add, remove, merge or reorder the numbered issues.
- Do NOT change any technical value: URLs, ports, credentials, field names,
  HTTP methods, status codes, or the cURL command. Reproduce them character for
  character, including any {{SECRET:...}} placeholder, which is substituted
  later.
- Keep every "Provided:" and "Please use:" line exactly as written, under the
  numbered issue it belongs to.
- Do NOT introduce facts, causes, advice or links that are not already present.
- Keep any API response block, and any sentence saying whether we ran the
  request, exactly as written. Never say the API was tested, called or run
  unless the email already says so.
- Do NOT include any signing formula or key-derivation explanation.
- Return the email body only, with no preamble and no commentary.
"""


def build(diagnosis: dict[str, Any], draft: str, endpoint: dict[str, Any],
          format_profile: dict[str, Any]) -> str:
    parts = [INSTRUCTION, ""]
    if format_profile:
        parts += ["## Format profile (how our team writes)",
                  json.dumps(format_profile, indent=2), ""]
    if endpoint:
        parts += ["## Endpoint documentation (the only source of truth)",
                  json.dumps(endpoint, indent=2), ""]
    parts += ["## Verified findings (authoritative — do not alter)",
              json.dumps(diagnosis, indent=2), "",
              "## Draft to rewrite", draft]
    return "\n".join(parts)
