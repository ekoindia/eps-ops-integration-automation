"""The exception taxonomy, organised by *what the caller should do next* rather than by what
went wrong.

That is the whole design: ``retryable`` is not a hint, it is the contract the pipeline's retry
loop reads.  Each subclass therefore *forces* its own value and ignores any attempt to override
it -- a caller must not be able to construct a retryable ``QuarantineError``, because retrying an
ambiguity would mean guessing at a credential, which is exactly what INV-4 forbids.
"""

from __future__ import annotations


class ProvisionError(Exception):
    """Base for every failure this pipeline raises deliberately.

    ``stage`` and ``csp_code`` are carried on the exception so a handler can log a structured
    record without re-deriving context it has already lost.  Nothing else is carried: an
    exception string routinely ends up in a log line or a state row, so it must not become a
    place where a credential hides.
    """

    #: Subclasses pin this; ``None`` means "honour whatever the caller passed".
    _forced_retryable: bool | None = None

    def __init__(
        self,
        message: str,
        *,
        stage: str | None = None,
        csp_code: str | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.stage = stage
        self.csp_code = csp_code
        self.retryable = self._forced_retryable if self._forced_retryable is not None else retryable

    def __str__(self) -> str:
        context = [f"{k}={v}" for k, v in (("stage", self.stage), ("csp", self.csp_code)) if v]
        return f"{self.message} [{', '.join(context)}]" if context else self.message

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}({self.message!r}, stage={self.stage!r}, "
            f"csp_code={self.csp_code!r}, retryable={self.retryable!r})"
        )


class ConfigError(ProvisionError):
    """A required setting is missing or malformed.

    Raised by ``config.require_*()`` naming the exact environment variable at fault.  Never
    retryable: no amount of waiting adds a variable to ``.env`` (INV-6).
    """

    _forced_retryable = False


class QuarantineError(ProvisionError):
    """**The INV-4 error.** An ambiguity that must never be guessed past.

    CSP code in the subject disagreeing with the body, zero or multiple DB rows, a
    ``DisplayName`` that cannot yield a username, a missing ``service_provider``, an
    authenticator that will not base64-decode to a UUID, a User Key that is not on the page.

    Never retryable and never auto-resumed -- the request parks for a human.  The alternative
    to parking is fabricating a credential, which is worse than stopping.
    """

    _forced_retryable = False


class TransientError(ProvisionError):
    """A failure that is plausibly gone on the next attempt: timeout, dropped channel, 5xx.

    Always retryable, bounded by ``MAX_ATTEMPTS``.  Note that "retryable" describes this
    *error*, not the stage it happened in -- the pipeline still refuses to retry a step that
    could double-create a 3scale account (INV-2).
    """

    _forced_retryable = True


class RunTimeLimitExceeded(TimeoutError):
    """``RUN_TIMEOUT_SECONDS`` expired: the whole run is over, not one request.

    **Deliberately not a** ``ProvisionError``, **and deliberately its own class.**  ``cli`` raises it
    from a ``SIGALRM`` handler, so it can surface inside any stage of any request.  Since
    2026-09-24 ``Pipeline.process`` ends in a last-resort ``except Exception`` that spends an
    attempt and moves on to the next mail -- which is right for a Playwright timeout from one
    browser step, and exactly wrong for this: caught there, the time box would cost the request in
    hand an attempt and then let the run carry on past its budget, holding the lock.  A distinct
    type is what lets those handlers re-raise this one and nothing else.  It subclasses
    ``TimeoutError`` so ``cli``'s existing handler and every ``except TimeoutError`` still see it.
    """
