"""Тесты разбора вывода ``uiautomator events``."""

from __future__ import annotations

import unittest

from android_test_helper.ui_events import (
    TYPE_VIEW_CLICKED,
    TYPE_VIEW_TEXT_CHANGED,
    TYPE_WINDOW_STATE_CHANGED,
    is_keyboard_package,
    parse_uiautomator_event_line,
)


class ParseUiEventTests(unittest.TestCase):
    def test_click_event(self) -> None:
        line = (
            "12-15 13:52:25.123 EventType: TYPE_VIEW_CLICKED; EventTime: 185419; "
            "PackageName: com.example.app; MovementGranularity: 0; Action: 0; "
            "[ ClassName: android.widget.Button; Text: [Войти]; "
            "ContentDescription: null; ItemCount: -1; IsEnabled: true; "
            "IsPassword: false; ]"
        )
        event = parse_uiautomator_event_line(line)
        assert event is not None
        self.assertEqual(event.event_type, TYPE_VIEW_CLICKED)
        self.assertEqual(event.event_time, 185419)
        self.assertEqual(event.package, "com.example.app")
        self.assertEqual(event.class_name, "android.widget.Button")
        self.assertEqual(event.text, "Войти")
        self.assertEqual(event.content_desc, "")
        self.assertFalse(event.is_password)
        self.assertEqual(event.timestamp, "12-15 13:52:25.123")
        element = event.to_element()
        self.assertEqual(element.label, "Войти")
        self.assertTrue(element.clickable)

    def test_text_changed_password_event(self) -> None:
        line = (
            "12-15 13:52:25.500 EventType: TYPE_VIEW_TEXT_CHANGED; EventTime: 10; "
            "PackageName: com.example.app; [ ClassName: android.widget.EditText; "
            "Text: [22]; ContentDescription: Пароль; IsEnabled: true; "
            "IsPassword: true; ]"
        )
        event = parse_uiautomator_event_line(line)
        assert event is not None
        self.assertEqual(event.event_type, TYPE_VIEW_TEXT_CHANGED)
        self.assertEqual(event.text, "22")
        self.assertEqual(event.content_desc, "Пароль")
        self.assertTrue(event.is_password)
        element = event.to_element()
        self.assertTrue(element.is_editable)
        self.assertTrue(element.password)

    def test_window_state_event(self) -> None:
        line = (
            "12-15 13:52:25.700 EventType: TYPE_WINDOW_STATE_CHANGED; EventTime: 11; "
            "PackageName: com.example.app; [ ClassName: com.example.app.LoginActivity; "
            "Text: [Вход]; ContentDescription: null; ]"
        )
        event = parse_uiautomator_event_line(line)
        assert event is not None
        self.assertEqual(event.event_type, TYPE_WINDOW_STATE_CHANGED)
        self.assertEqual(event.short_class, "LoginActivity")
        self.assertEqual(event.text, "Вход")

    def test_null_text_and_empty_list(self) -> None:
        line = (
            "12-15 13:52:25.700 EventType: TYPE_VIEW_FOCUSED; EventTime: 12; "
            "PackageName: com.example.app; [ ClassName: android.widget.Button; "
            "Text: []; ContentDescription: null; ]"
        )
        event = parse_uiautomator_event_line(line)
        assert event is not None
        self.assertEqual(event.text, "")
        self.assertEqual(event.content_desc, "")

    def test_service_lines_are_ignored(self) -> None:
        self.assertIsNone(parse_uiautomator_event_line(""))
        self.assertIsNone(parse_uiautomator_event_line("error: could not connect to uiautomator"))

    def test_keyboard_package_detection(self) -> None:
        self.assertTrue(
            is_keyboard_package("com.google.android.inputmethod.latin", "com.example.app")
        )
        self.assertFalse(
            is_keyboard_package("com.example.app", "com.example.app")
        )
        self.assertFalse(is_keyboard_package("com.example.app"))


if __name__ == "__main__":
    unittest.main()
