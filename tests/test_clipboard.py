"""Тесты формата HTML для буфера обмена."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from android_test_helper.clipboard import build_cf_html, copy_rich_clipboard


class CfHtmlTests(unittest.TestCase):
    def test_offsets_are_byte_accurate_and_point_to_body_fragment(self) -> None:
        document = (
            "<!doctype html><html><body><h1>Привет</h1>"
            "<p>Текст отчёта</p></body></html>"
        )
        payload = build_cf_html(document)
        header = payload[: payload.index(b"<!doctype")]
        values: dict[str, int] = {}
        for line in header.decode("ascii").splitlines()[1:]:
            key, value = line.split(":", 1)
            values[key] = int(value)

        encoded = document.encode("utf-8")
        self.assertEqual(payload[values["StartHTML"]:values["EndHTML"]], encoded)
        self.assertEqual(
            payload[values["StartFragment"]:values["EndFragment"]],
            "<h1>Привет</h1><p>Текст отчёта</p>".encode("utf-8"),
        )
        self.assertTrue(header.startswith(b"Version:0.9\r\n"))
        self.assertEqual(payload[:values["StartHTML"]], header)

    def test_document_without_body_uses_whole_html_as_fragment(self) -> None:
        payload = build_cf_html("<p>Без body</p>")
        header = payload[: payload.index(b"<p>")]
        values: dict[str, int] = {}
        for line in header.decode("ascii").splitlines()[1:]:
            key, value = line.split(":", 1)
            values[key] = int(value)
        self.assertEqual(
            payload[values["StartFragment"]:values["EndFragment"]],
            "<p>Без body</p>".encode("utf-8"),
        )


class ClipboardFallbackTests(unittest.TestCase):
    def test_non_windows_uses_text_fallback(self) -> None:
        with patch("android_test_helper.clipboard.os.name", "posix"):
            self.assertFalse(
                copy_rich_clipboard(
                    html="<html><body>Отчёт</body></html>",
                    rtf="{\\rtf1 текст}",
                    text="Отчёт",
                )
            )


if __name__ == "__main__":
    unittest.main()
