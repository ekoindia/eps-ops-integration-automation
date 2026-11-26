"""No real `.env` secret appears in anything git would commit.

Ported from `server_creds_share/tests/unit/test_invariants.py` on 2026-09-22, where the same
guard had been watching the retired `API_KEY` instead of the live `JWT_SECRET` -- and this
package had no equivalent at all. Every other secret check here reasons about *shapes*; this
one reads the developer's actual `.env` and looks for its values, because runtime redaction
cannot help with a credential that reached git history.

Skips when there is no `.env` (CI has nothing to leak) and outside a git work tree: a deployed
copy ships without `.git`, and "no repository" must not read as "everything is committable".

**The `STAGING_*` credentials are deliberately not on the list.** They are the fixed UAT
constants every partner shares; the bundle publishes them and a confirmed-staging reply exists
to state them in full, so they appear in tests and docs by design. Adding them would make this
test fail on honest content and get skipped, which is how a guard stops guarding.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

#: Keys whose VALUES are secrets. Keep in step with `.env.example`: a secret added there and
#: not here is the exact way the sibling package's copy of this test went blind.
SECRET_ENV_KEYS = (
    # Forges a token for both services, any subject, any expiry.
    "JWT_SECRET",
    "GROQ_API_KEY",
    "GMAIL_CLIENT_ID",
    "GMAIL_CLIENT_SECRET",
    "SSH_JUMP_PASSWORD",
    "SSH_BASTION_PASSWORD",
    "SSH_INTERNAL_PASSWORD",
    "MYSQL_PASSWORD",
)


def _env_secrets(env_path: Path) -> dict[str, str]:
    secrets: dict[str, str] = {}
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip().strip("'\"")
        # Short values would match by coincidence and make this test useless.
        if key.strip() in SECRET_ENV_KEYS and len(value) >= 6:
            secrets[key.strip()] = value
    return secrets


def test_no_real_env_value_appears_in_a_committable_file() -> None:
    env_path = ROOT / ".env"
    if not env_path.exists():
        pytest.skip("no .env on this machine -- nothing to compare against")

    inside = subprocess.run(
        ["git", "rev-parse", "--is-inside-work-tree"],
        cwd=ROOT, check=False, capture_output=True, text=True,
    )
    if inside.returncode != 0 or inside.stdout.strip() != "true":
        pytest.skip("not a git work tree -- nothing here can be committed")

    secrets = _env_secrets(env_path)
    if not secrets:
        pytest.skip(".env carries no populated secret values")

    # Tracked files plus untracked-but-not-ignored ones: exactly what `git add -A` would stage.
    # One call, rather than a `check-ignore` per file as the sibling copy does.
    listed = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", "."],
        cwd=ROOT, check=True, capture_output=True, text=True,
    ).stdout.split("\0")

    leaks: list[str] = []
    for name in filter(None, listed):
        path = ROOT / name
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        leaks.extend(f"{name} contains the value of {key}" for key, v in secrets.items() if v in text)

    assert not leaks, "a real credential is in a committable file:\n" + "\n".join(leaks)


def test_the_list_covers_every_secret_key_in_env_example() -> None:
    """The failure this port exists to prevent: a secret documented in `.env.example` that this
    list never learned about. Judged by name, so a new `*_PASSWORD`, `*_SECRET` or `*_API_KEY`
    fails here until somebody decides which side of the line it sits on."""
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    keys = {line.split("=", 1)[0].strip() for line in example.splitlines() if "=" in line and not line.lstrip().startswith("#")}
    secretish = {
        k for k in keys
        if k.endswith(("_PASSWORD", "_SECRET", "_API_KEY", "_CLIENT_ID"))
        and not k.startswith("STAGING_")  # published UAT constants, see the module docstring
    }
    assert secretish <= set(SECRET_ENV_KEYS), f"not guarded: {sorted(secretish - set(SECRET_ENV_KEYS))}"
