"""Shared normalization for optional HTML catalog query parameters."""

from typing import Annotated

from pydantic import AfterValidator, BeforeValidator


def blank_query_to_none(value: object) -> object:
    """Treat an empty or whitespace-only query value as an omitted filter."""
    if isinstance(value, str) and not value.strip():
        return None
    return value


def positive_int_or_none(value: int | None) -> int | None:
    """Reject nonpositive integers after blank values have become None."""
    if value is not None and value < 1:
        raise ValueError("must be greater than or equal to 1")
    return value


BlankQueryAsNone = BeforeValidator(blank_query_to_none)
OptionalPositiveIntQuery = Annotated[
    int | None,
    BeforeValidator(blank_query_to_none),
    AfterValidator(positive_int_or_none),
]
