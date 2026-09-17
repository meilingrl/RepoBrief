"""Tests for repository and date input rules."""

import argparse
from datetime import date, datetime, timezone

import pytest

from repobrief.cli.collect import positive_integer
from repobrief.domain.collection_rules import (
    parse_repository,
    resolve_date_range,
    subtract_calendar_months,
)
from repobrief.domain.errors import InputError


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("octocat/Hello-World", "octocat/Hello-World"),
        (" https://github.com/octocat/Hello-World ", "octocat/Hello-World"),
        ("https://github.com/octocat/Hello-World/", "octocat/Hello-World"),
        ("https://github.com/octocat/Hello-World.git", "octocat/Hello-World"),
        ("https://github.com:443/octocat/Hello-World", "octocat/Hello-World"),
    ],
)
def test_parse_repository_accepts_frozen_forms(value: str, expected: str) -> None:
    assert parse_repository(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        "",
        "octocat",
        "octocat/Hello-World/issues",
        "https://github.com/octocat/Hello-World/issues",
        "http://github.com/octocat/Hello-World",
        "https://example.com/octocat/Hello-World",
        "https://github.com/octocat/Hello-World?tab=readme",
        "https://user:secret@github.com/octocat/Hello-World",
        "https://github.com:8443/octocat/Hello-World",
        "../Hello-World",
        "octocat/repo name",
    ],
)
def test_parse_repository_rejects_ambiguous_or_unsafe_forms(value: str) -> None:
    with pytest.raises(InputError):
        parse_repository(value)


def test_default_date_range_uses_twelve_calendar_months() -> None:
    start, end_exclusive = resolve_date_range(None, None, today=date(2024, 2, 29))

    assert start == datetime(2023, 2, 28, tzinfo=timezone.utc)
    assert end_exclusive == datetime(2024, 3, 1, tzinfo=timezone.utc)


def test_each_date_can_be_overridden_independently() -> None:
    start, end_exclusive = resolve_date_range(
        "2024-01-15", None, today=date(2024, 2, 29)
    )
    assert start == datetime(2024, 1, 15, tzinfo=timezone.utc)
    assert end_exclusive == datetime(2024, 3, 1, tzinfo=timezone.utc)

    start, end_exclusive = resolve_date_range(
        None, "2024-04-30", today=date(2026, 1, 1)
    )
    assert start == datetime(2023, 4, 30, tzinfo=timezone.utc)
    assert end_exclusive == datetime(2024, 5, 1, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    ("from_value", "to_value"),
    [
        ("2024/01/01", "2024-02-01"),
        ("2024-02-02", "2024-02-01"),
        ("1969-12-31", "2024-02-01"),
        ("2024-01-01", "2099-12-31"),
    ],
)
def test_invalid_date_ranges_raise_input_error(from_value: str, to_value: str) -> None:
    with pytest.raises(InputError):
        resolve_date_range(from_value, to_value)


def test_subtract_calendar_months_clamps_month_end() -> None:
    assert subtract_calendar_months(date(2024, 3, 31), 1) == date(2024, 2, 29)


def test_positive_integer_for_argparse() -> None:
    assert positive_integer("100") == 100
    with pytest.raises(argparse.ArgumentTypeError):
        positive_integer("0")
    with pytest.raises(argparse.ArgumentTypeError):
        positive_integer("not-a-number")
