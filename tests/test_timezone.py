import unittest
from datetime import datetime, timedelta, timezone

from app.core.timezone import (
    WIB,
    format_wib,
    format_wib_input,
    parse_wib_datetime,
    to_wib,
)


class TimezoneHelperTests(unittest.TestCase):
    def test_wib_is_utc_plus_seven(self) -> None:
        self.assertEqual(WIB.utcoffset(None), timedelta(hours=7))
        self.assertEqual(WIB.tzname(None), "WIB")

    def test_naive_input_is_interpreted_as_wib(self) -> None:
        parsed = parse_wib_datetime("2026-11-13T09:30")
        self.assertEqual(
            parsed,
            datetime(2026, 11, 13, 2, 30, tzinfo=timezone.utc),
        )
        self.assertEqual(parsed.tzinfo, timezone.utc)

    def test_naive_input_accepts_space_separator(self) -> None:
        parsed = parse_wib_datetime("2026-11-13 09:30")
        self.assertEqual(
            parsed,
            datetime(2026, 11, 13, 2, 30, tzinfo=timezone.utc),
        )

    def test_explicit_offset_is_honored(self) -> None:
        parsed = parse_wib_datetime("2026-11-13T09:30:00+07:00")
        self.assertEqual(
            parsed,
            datetime(2026, 11, 13, 2, 30, tzinfo=timezone.utc),
        )

    def test_utc_input_is_converted(self) -> None:
        parsed = parse_wib_datetime("2026-11-13T02:30:00Z")
        self.assertEqual(
            parsed,
            datetime(2026, 11, 13, 2, 30, tzinfo=timezone.utc),
        )

    def test_surrounding_whitespace_is_ignored(self) -> None:
        parsed = parse_wib_datetime("  2026-11-13T09:30  ")
        self.assertEqual(
            parsed,
            datetime(2026, 11, 13, 2, 30, tzinfo=timezone.utc),
        )

    def test_blank_and_non_text_values_are_rejected(self) -> None:
        for value in ("", "   ", None, 123, object()):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    parse_wib_datetime(value)

    def test_date_only_value_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            parse_wib_datetime("2026-11-13")

    def test_malformed_value_is_rejected(self) -> None:
        for value in (
            "not-a-date",
            "2026-13-01T09:00",
            "2026-11-13T25:00",
            "2026-11-13T09:00junk",
        ):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    parse_wib_datetime(value)

    def test_to_wib_converts_aware_utc(self) -> None:
        self.assertEqual(
            to_wib(datetime(2026, 11, 13, 2, 30, tzinfo=timezone.utc)),
            datetime(2026, 11, 13, 9, 30, tzinfo=WIB),
        )

    def test_to_wib_treats_naive_values_as_utc(self) -> None:
        self.assertEqual(
            to_wib(datetime(2026, 11, 13, 2, 30)),
            datetime(2026, 11, 13, 9, 30, tzinfo=WIB),
        )

    def test_format_wib_renders_display_value(self) -> None:
        self.assertEqual(
            format_wib(datetime(2026, 11, 13, 2, 30, tzinfo=timezone.utc)),
            "2026-11-13 09:30",
        )
        self.assertEqual(
            format_wib(
                datetime(2026, 11, 13, 2, 30, tzinfo=timezone.utc),
                "%H:%M",
            ),
            "09:30",
        )

    def test_format_wib_renders_none_as_empty(self) -> None:
        self.assertEqual(format_wib(None), "")

    def test_format_wib_input_returns_local_input_value(self) -> None:
        self.assertEqual(
            format_wib_input(datetime(2026, 11, 13, 2, 30, tzinfo=timezone.utc)),
            "2026-11-13T09:30",
        )

    def test_parse_and_format_round_trip(self) -> None:
        parsed = parse_wib_datetime("2026-11-13T09:30")
        self.assertEqual(format_wib_input(parsed), "2026-11-13T09:30")


if __name__ == "__main__":
    unittest.main()
