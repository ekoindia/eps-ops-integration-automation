"""A cap on live OCR calls per run.

Groq's on-demand tier allows 8000 tokens a minute and an image costs roughly
2400, so four screenshots in a minute is the ceiling. One thread full of them
can exhaust the quota and stall every thread behind it -- a live run of twenty
threads spent its whole time in rate-limit backoff and drafted nothing.

Cache hits are free and are not counted.
"""

from __future__ import annotations


class OcrBudget:
    __slots__ = ("limit", "spent")

    def __init__(self, limit: int = 12) -> None:
        self.limit = limit
        self.spent = 0

    def reset(self) -> None:
        self.spent = 0

    @property
    def exhausted(self) -> bool:
        return self.spent >= self.limit

    def take(self) -> None:
        self.spent += 1
