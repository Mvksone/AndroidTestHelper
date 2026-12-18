"""Тесты разбора getevent и распознавания жестов."""

from __future__ import annotations

import unittest

from android_test_helper.event_parser import (
    GetEventParser,
    key_label_for_code,
    parse_getevent_line,
)
from android_test_helper.models import DisplayInfo, TouchConfig

DISPLAY = DisplayInfo(1080, 2400, 0)
TOUCH = TouchConfig(
    device_path="/dev/input/event2",
    name="goldfish_touch",
    x_min=0,
    x_max=32767,
    y_min=0,
    y_max=32767,
    x_axis_name="ABS_MT_POSITION_X",
    y_axis_name="ABS_MT_POSITION_Y",
)


def line(event_type: str, code: str, value, ts: float, device: str = "/dev/input/event2") -> str:
    if isinstance(value, str):
        formatted = value
    elif value < 0:
        formatted = f"{value & 0xFFFFFFFF:08x}"
    else:
        formatted = f"{value:08x}"
    return f"[  {ts:.6f}] {device}: {event_type:<12} {code:<20} {formatted}"


class ParseLineTests(unittest.TestCase):
    def test_absolute_event_with_timestamp_and_device(self) -> None:
        parsed = parse_getevent_line(line("EV_ABS", "ABS_MT_POSITION_X", 0x4000, 1.0))
        self.assertEqual(parsed, ("EV_ABS", "ABS_MT_POSITION_X", 0x4000, 1.0))

    def test_key_event_with_down_label(self) -> None:
        parsed = parse_getevent_line("[  2.000000] EV_KEY KEY_BACK DOWN")
        self.assertEqual(parsed, ("EV_KEY", "KEY_BACK", 1, 2.0))

    def test_key_event_numeric_value_and_second_column(self) -> None:
        parsed = parse_getevent_line(line("EV_KEY", "KEY_BACK", 1, 2.0))
        self.assertEqual(parsed, ("EV_KEY", "KEY_BACK", 1, 2.0))

    def test_tracking_id_minus_one(self) -> None:
        parsed = parse_getevent_line(line("EV_ABS", "ABS_MT_TRACKING_ID", -1, 3.0))
        assert parsed is not None
        self.assertEqual(parsed[2], -1)

    def test_line_with_device_before_timestamp(self) -> None:
        parsed = parse_getevent_line(
            "/dev/input/event2: [ 4.500000] EV_SYN SYN_REPORT 00000000"
        )
        self.assertEqual(parsed, ("EV_SYN", "SYN_REPORT", 0, 4.5))

    def test_service_lines_are_ignored(self) -> None:
        self.assertIsNone(parse_getevent_line("add device 1: /dev/input/event2"))
        self.assertIsNone(parse_getevent_line('  name:     "goldfish_touch"'))
        self.assertIsNone(parse_getevent_line(""))
        self.assertIsNone(parse_getevent_line("could not get driver version"))

    def test_decimal_last_column_is_used(self) -> None:
        parsed = parse_getevent_line("EV_ABS ABS_MT_POSITION_X 000003c4 964")
        self.assertEqual(parsed, ("EV_ABS", "ABS_MT_POSITION_X", 964, None))


class GestureTests(unittest.TestCase):
    def setUp(self) -> None:
        self.parser = GetEventParser(DISPLAY, TOUCH)

    def feed_all(self, events: list[str]) -> list:
        gestures = []
        for event in events:
            gestures.extend(self.parser.feed(event))
        return gestures

    def touch_down(self, ts: float, x: int = 0x4000, y: int = 0x4000, slot: int = 0) -> list[str]:
        return [
            line("EV_ABS", "ABS_MT_SLOT", slot, ts),
            line("EV_ABS", "ABS_MT_TRACKING_ID", slot, ts),
            line("EV_ABS", "ABS_MT_POSITION_X", x, ts),
            line("EV_ABS", "ABS_MT_POSITION_Y", y, ts),
            line("EV_SYN", "SYN_REPORT", 0, ts),
        ]

    def touch_up(self, ts: float, slot: int = 0) -> list[str]:
        return [
            line("EV_ABS", "ABS_MT_SLOT", slot, ts),
            line("EV_ABS", "ABS_MT_TRACKING_ID", -1, ts),
            line("EV_SYN", "SYN_REPORT", 0, ts),
        ]

    def move(self, ts: float, x: int, y: int, slot: int = 0) -> list[str]:
        return [
            line("EV_ABS", "ABS_MT_SLOT", slot, ts),
            line("EV_ABS", "ABS_MT_POSITION_X", x, ts),
            line("EV_ABS", "ABS_MT_POSITION_Y", y, ts),
            line("EV_SYN", "SYN_REPORT", 0, ts),
        ]

    def test_tap(self) -> None:
        gestures = self.feed_all(self.touch_down(1.0) + self.touch_up(1.1))
        self.assertEqual(len(gestures), 1)
        self.assertEqual(gestures[0].action, "tap")
        self.assertEqual(gestures[0].description, "Тап: (540, 1200)")

    def test_long_press(self) -> None:
        gestures = self.feed_all(self.touch_down(1.0) + self.touch_up(2.2))
        self.assertEqual(len(gestures), 1)
        self.assertEqual(gestures[0].action, "long_press")
        self.assertIn("Долгое нажатие", gestures[0].description)
        self.assertIn("1,2 с", gestures[0].description)

    def test_small_jitter_is_tap(self) -> None:
        gestures = self.feed_all(
            self.touch_down(1.0) + self.move(1.05, 0x4002, 0x4001) + self.touch_up(1.15)
        )
        self.assertEqual(gestures[0].action, "tap")

    def test_swipe(self) -> None:
        gestures = self.feed_all(
            self.touch_down(1.0, x=0x4000, y=0x5DC0)
            + self.move(1.1, x=0x3000, y=0x4000)
            + self.move(1.2, x=0x2000, y=0x2000)
            + self.touch_up(1.25)
        )
        self.assertEqual(len(gestures), 1)
        self.assertEqual(gestures[0].action, "swipe")
        self.assertTrue(gestures[0].description.startswith("Свайп: ("))
        self.assertIn("→", gestures[0].description)

    def test_swipe_back_to_start_is_still_swipe(self) -> None:
        gestures = self.feed_all(
            self.touch_down(1.0)
            + self.move(1.1, 0x7000, 0x4000)
            + self.move(1.2, 0x4000, 0x4000)
            + self.touch_up(1.3)
        )
        self.assertEqual(gestures[0].action, "swipe")

    def test_navigation_key(self) -> None:
        gestures = self.feed_all([line("EV_KEY", "KEY_BACK", "DOWN", 1.0)])
        self.assertEqual(len(gestures), 1)
        self.assertEqual(gestures[0].action, "key")
        self.assertEqual(gestures[0].description, "Нажата кнопка: Назад")

    def test_hardware_keyboard_text_input(self) -> None:
        gestures = self.feed_all(
            [
                line("EV_KEY", "KEY_H", "DOWN", 1.0),
                line("EV_KEY", "KEY_H", "UP", 1.05),
                line("EV_KEY", "KEY_I", "DOWN", 1.1),
                line("EV_KEY", "KEY_I", "UP", 1.15),
            ]
        )
        self.assertEqual([gesture.action for gesture in gestures], ["input", "input"])
        self.assertEqual([gesture.text for gesture in gestures], ["h", "hi"])
        self.assertEqual(gestures[-1].description, "Ввод текста: «hi»")

    def test_hardware_keyboard_shift_and_space(self) -> None:
        gestures = self.feed_all(
            [
                line("EV_KEY", "KEY_LEFTSHIFT", "DOWN", 1.0),
                line("EV_KEY", "KEY_H", "DOWN", 1.1),
                line("EV_KEY", "KEY_LEFTSHIFT", "UP", 1.15),
                line("EV_KEY", "KEY_SPACE", "DOWN", 1.2),
                line("EV_KEY", "KEY_1", "DOWN", 1.3),
            ]
        )
        self.assertEqual(gestures[-1].text, "H 1")

    def test_hardware_backspace_removes_character(self) -> None:
        gestures = self.feed_all(
            [
                line("EV_KEY", "KEY_A", "DOWN", 1.0),
                line("EV_KEY", "KEY_B", "DOWN", 1.1),
                line("EV_KEY", "KEY_BACKSPACE", "DOWN", 1.2),
            ]
        )
        self.assertEqual([gesture.text for gesture in gestures], ["a", "ab", "a"])

    def test_enter_resets_text_buffer(self) -> None:
        gestures = self.feed_all(
            [
                line("EV_KEY", "KEY_A", "DOWN", 1.0),
                line("EV_KEY", "KEY_ENTER", "DOWN", 1.1),
                line("EV_KEY", "KEY_B", "DOWN", 1.2),
            ]
        )
        self.assertEqual([gesture.action for gesture in gestures], ["input", "key", "input"])
        self.assertEqual(gestures[-1].text, "b")

    def test_tab_is_not_a_step_and_resets_text_buffer(self) -> None:
        gestures = self.feed_all(
            [
                line("EV_KEY", "KEY_A", "DOWN", 1.0),
                line("EV_KEY", "KEY_TAB", "DOWN", 1.1),
                line("EV_KEY", "KEY_B", "DOWN", 1.2),
            ]
        )
        self.assertEqual(
            [(gesture.action, gesture.text) for gesture in gestures],
            [("input", "a"), ("tab", ""), ("input", "b")],
        )

    def test_touch_gesture_has_coordinates_for_ui_resolution(self) -> None:
        gestures = self.feed_all(self.touch_down(1.0) + self.touch_up(1.1))
        self.assertEqual(gestures[0].start, (540, 1200))
        self.assertEqual(gestures[0].end, (540, 1200))

    def test_key_release_and_repeat_are_ignored(self) -> None:
        gestures = self.feed_all(
            [
                line("EV_KEY", "KEY_BACK", "REPEAT", 1.0),
                line("EV_KEY", "KEY_BACK", "UP", 1.1),
                line("EV_KEY", "KEY_VOLUMEUP", "DOWN", 1.2),
            ]
        )
        self.assertEqual(len(gestures), 1)
        self.assertEqual(gestures[0].description, "Нажата кнопка: Громкость +")

    def test_two_finger_gesture(self) -> None:
        events = [
            line("EV_ABS", "ABS_MT_SLOT", 0, 1.0),
            line("EV_ABS", "ABS_MT_TRACKING_ID", 10, 1.0),
            line("EV_ABS", "ABS_MT_POSITION_X", 0x3000, 1.0),
            line("EV_ABS", "ABS_MT_POSITION_Y", 0x4000, 1.0),
            line("EV_ABS", "ABS_MT_SLOT", 1, 1.0),
            line("EV_ABS", "ABS_MT_TRACKING_ID", 11, 1.0),
            line("EV_ABS", "ABS_MT_POSITION_X", 0x5000, 1.0),
            line("EV_ABS", "ABS_MT_POSITION_Y", 0x4000, 1.0),
            line("EV_SYN", "SYN_REPORT", 0, 1.0),
            line("EV_ABS", "ABS_MT_SLOT", 0, 1.1),
            line("EV_ABS", "ABS_MT_POSITION_X", 0x2000, 1.1),
            line("EV_ABS", "ABS_MT_SLOT", 1, 1.1),
            line("EV_ABS", "ABS_MT_POSITION_X", 0x6000, 1.1),
            line("EV_SYN", "SYN_REPORT", 0, 1.1),
            line("EV_ABS", "ABS_MT_SLOT", 0, 1.2),
            line("EV_ABS", "ABS_MT_TRACKING_ID", -1, 1.2),
            line("EV_ABS", "ABS_MT_SLOT", 1, 1.2),
            line("EV_ABS", "ABS_MT_TRACKING_ID", -1, 1.2),
            line("EV_SYN", "SYN_REPORT", 0, 1.2),
        ]
        gestures = self.feed_all(events)
        self.assertEqual(len(gestures), 1)
        self.assertEqual(gestures[0].action, "multi")
        self.assertIn("Мультитач (2 пальца)", gestures[0].description)

    def test_protocol_a(self) -> None:
        events = [
            line("EV_ABS", "ABS_MT_POSITION_X", 0x4000, 1.0),
            line("EV_ABS", "ABS_MT_POSITION_Y", 0x4000, 1.0),
            line("EV_SYN", "SYN_MT_REPORT", 0, 1.0),
            line("EV_SYN", "SYN_REPORT", 0, 1.0),
            line("EV_SYN", "SYN_REPORT", 0, 1.1),
        ]
        gestures = self.feed_all(events)
        self.assertEqual(len(gestures), 1)
        self.assertEqual(gestures[0].action, "tap")
        self.assertEqual(gestures[0].description, "Тап: (540, 1200)")

    def test_single_touch_device(self) -> None:
        touch = TouchConfig(
            device_path="/dev/input/event1",
            x_min=0,
            x_max=1079,
            y_min=0,
            y_max=2399,
            x_axis_name="ABS_X",
            y_axis_name="ABS_Y",
        )
        parser = GetEventParser(DISPLAY, touch)
        events = [
            line("EV_ABS", "ABS_X", 540, 1.0),
            line("EV_ABS", "ABS_Y", 1200, 1.0),
            line("EV_KEY", "BTN_TOUCH", "DOWN", 1.0),
            line("EV_SYN", "SYN_REPORT", 0, 1.0),
            line("EV_KEY", "BTN_TOUCH", "UP", 1.2),
            line("EV_SYN", "SYN_REPORT", 0, 1.2),
        ]
        gestures = []
        for event in events:
            gestures.extend(parser.feed(event))
        self.assertEqual(len(gestures), 1)
        self.assertEqual(gestures[0].action, "tap")
        self.assertEqual(gestures[0].description, "Тап: (540, 1200)")

    def test_rotation_90_maps_axes(self) -> None:
        rotated = DisplayInfo(1080, 2400, rotation=1)
        parser = GetEventParser(rotated, TOUCH)
        events = self.touch_down(1.0) + self.touch_up(1.1)
        gestures = []
        for event in events:
            gestures.extend(parser.feed(event))
        self.assertEqual(gestures[0].description, "Тап: (1200, 539)")

    def test_touch_without_slot_tracking_id_uses_slot_zero(self) -> None:
        gestures = self.feed_all(
            [
                line("EV_ABS", "ABS_MT_TRACKING_ID", 0, 1.0),
                line("EV_ABS", "ABS_MT_POSITION_X", 0x4000, 1.0),
                line("EV_ABS", "ABS_MT_POSITION_Y", 0x4000, 1.0),
                line("EV_SYN", "SYN_REPORT", 0, 1.0),
                line("EV_ABS", "ABS_MT_TRACKING_ID", -1, 1.1),
                line("EV_SYN", "SYN_REPORT", 0, 1.1),
            ]
        )
        self.assertEqual(gestures[0].action, "tap")

    def test_incomplete_touch_is_not_reported(self) -> None:
        gestures = self.feed_all(self.touch_down(1.0))
        self.assertEqual(gestures, [])

    def test_keycode_labels_match_getevent_labels(self) -> None:
        self.assertEqual(key_label_for_code("KEYCODE_BACK"), "Назад")
        self.assertEqual(key_label_for_code("KEYCODE_VOLUME_UP"), "Громкость +")
        self.assertEqual(key_label_for_code("KEYCODE_APP_SWITCH"), "Недавние приложения")
        self.assertEqual(key_label_for_code("KEYCODE_A"), "")
        self.assertEqual(key_label_for_code("KEYCODE_SPACE"), "")


if __name__ == "__main__":
    unittest.main()
