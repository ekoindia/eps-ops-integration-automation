"""Pagination: one envelope, one set of rules, applied by every listing route.

The envelope carries ``total`` as well as the page. A table rendering ``items``
alone cannot tell "these are the nine refusals" from "these are nine of the
four hundred", and the second is the one an operator needs to see. Every store
method behind these routes returns ``(rows, total)`` from one ``WHERE`` clause,
so the count can never describe a different filter from the rows.

Asking for more than ``API_MAX_PAGE_SIZE`` is a 422, never a silent trim: a
silently-capped page reads exactly like a complete one.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class Page[T](BaseModel):
    """One page of results, with enough context to draw a pager in one request."""

    model_config = ConfigDict(extra="forbid")

    items: list[T]
    #: Rows matching the filter, not rows on this page.
    total: int = Field(ge=0)
    page: int = Field(ge=1)
    page_size: int = Field(ge=1)
    #: Total pages at this size. ``0`` when nothing matched -- not ``1``, because
    #: "page 1 of 1" for an empty result invites a UI to render an empty page as
    #: though it were a real one.
    pages: int = Field(ge=0)
    has_next: bool

    @classmethod
    def build(cls, items: list[T], *, total: int, page: int, page_size: int) -> Page[T]:
        pages = -(-total // page_size) if total else 0
        return cls(
            items=items,
            total=total,
            page=page,
            page_size=page_size,
            pages=pages,
            has_next=page < pages,
        )


class PageParams(BaseModel):
    """Resolved paging for one request. Built by the ``page_params`` dependency."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    page: int
    page_size: int

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.page_size

    @property
    def limit(self) -> int:
        return self.page_size
