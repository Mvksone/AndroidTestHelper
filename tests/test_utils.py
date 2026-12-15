"""Тесты вспомогательных функций."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from android_test_helper.utils import format_datetime, format_elapsed, safe_filename, steps_word


class FormattingTests(unittest.TestCase):
    def test_format_datetime_with_offset(self) -> None:
        moment = datetime(2026, 12, 14, 16, 50, 23, tzinfo=timezone(timedelta(hours=3)))
        self.assertEqual(format_datetime(moment), "14.12.2026 16:50:23 UTC+03:00")

    def test_format_datetime_negative_offset(self) -> None:
        moment = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone(timedelta(hours=-5)))
        self.assertEqual(format_datetime(moment), "02.01.2026 03:04:05 UTC-05:00")

    def test_format_elapsed(self) -> None:
        self.assertEqual(format_elapsed(0), "00:00")
        self.assertEqual(format_elapsed(65.9), "01:05")
        self.assertEqual(format_elapsed(3725), "01:02:05")

    def test_steps_word(self) -> None:
        self.assertEqual(steps_word(0), "шагов")
        self.assertEqual(steps_word(1), "шаг")
        self.assertEqual(steps_word(2), "шага")
        self.assertEqual(steps_word(5), "шагов")
        self.assertEqual(steps_word(11), "шагов")
        self.assertEqual(steps_word(21), "шаг")
        self.assertEqual(steps_word(22), "шага")

    def test_safe_filename(self) -> None:
        self.assertEqual(safe_filename("com.example.app"), "com.example.app")
        self.assertEqual(safe_filename("com/evil:name?"), "com_evil_name")
        self.assertEqual(safe_filename("..."), "report")
        self.assertEqual(safe_filename("a b/c", fallback="x"), "a_b_c")


if __name__ == "__main__":
    unittest.main()
