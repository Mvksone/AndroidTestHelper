"""Интеграционные тесты Recorder с поддельным adb."""

from __future__ import annotations

import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from android_test_helper.event_parser import Gesture
from android_test_helper.models import DisplayInfo, Step, TouchConfig, UiElement
from android_test_helper.recorder import Recorder
from android_test_helper.report import humanize_step
from android_test_helper.screen_context import parse_logcat_line
from android_test_helper.ui_hierarchy import UiSnapshot, field_key as ui_field_key
from android_test_helper.ui_events import (
    TYPE_VIEW_CLICKED,
    TYPE_VIEW_SCROLLED,
    UiEvent,
)

PNG = b"\x89PNG\r\n\x1a\n" + b"fake-png"
DISPLAY = DisplayInfo(1080, 2400, 0)
TOUCH = TouchConfig(
    device_path="/dev/input/event2",
    name="touch",
    x_min=0,
    x_max=32767,
    y_min=0,
    y_max=32767,
)


def ev(event_type: str, code: str, value, ts: float) -> str:
    formatted = f"{value & 0xFFFFFFFF:08x}"
    return f"[  {ts:.6f}] /dev/input/event2: {event_type:<12} {code:<20} {formatted}"


def tap_lines() -> list[str]:
    return [
        ev("EV_ABS", "ABS_MT_TRACKING_ID", 0, 1.0),
        ev("EV_ABS", "ABS_MT_POSITION_X", 0x4000, 1.0),
        ev("EV_ABS", "ABS_MT_POSITION_Y", 0x4000, 1.0),
        ev("EV_SYN", "SYN_REPORT", 0, 1.0),
        ev("EV_ABS", "ABS_MT_TRACKING_ID", -1, 1.1),
        ev("EV_SYN", "SYN_REPORT", 0, 1.1),
    ]


def two_tap_lines() -> list[str]:
    lines: list[str] = []
    for start in (1.0, 2.0):
        lines.extend(
            [
                ev("EV_ABS", "ABS_MT_TRACKING_ID", 0, start),
                ev("EV_ABS", "ABS_MT_POSITION_X", 0x4000, start),
                ev("EV_ABS", "ABS_MT_POSITION_Y", 0x4000, start),
                ev("EV_SYN", "SYN_REPORT", 0, start),
                ev("EV_ABS", "ABS_MT_TRACKING_ID", -1, start + 0.1),
                ev("EV_SYN", "SYN_REPORT", 0, start + 0.1),
            ]
        )
    return lines


def swipe_lines() -> list[str]:
    return [
        ev("EV_ABS", "ABS_MT_TRACKING_ID", 0, 1.0),
        ev("EV_ABS", "ABS_MT_POSITION_X", 0x2000, 1.0),
        ev("EV_ABS", "ABS_MT_POSITION_Y", 0x7000, 1.0),
        ev("EV_SYN", "SYN_REPORT", 0, 1.0),
        ev("EV_ABS", "ABS_MT_POSITION_X", 0x2000, 1.05),
        ev("EV_ABS", "ABS_MT_POSITION_Y", 0x3000, 1.05),
        ev("EV_SYN", "SYN_REPORT", 0, 1.05),
        ev("EV_ABS", "ABS_MT_TRACKING_ID", -1, 1.1),
        ev("EV_SYN", "SYN_REPORT", 0, 1.1),
    ]


class BlockingStream:
    def __init__(self, lines: list[str], release: threading.Event) -> None:
        self._lines = lines
        self._release = release
        self._index = 0

    def __iter__(self):
        return self

    def __next__(self):
        if self._index < len(self._lines):
            line = self._lines[self._index]
            self._index += 1
            return line
        self._release.wait(3.0)
        raise StopIteration


class FakeProc:
    def __init__(self, lines: list[str]) -> None:
        self._release = threading.Event()
        self.stdout = BlockingStream(lines, self._release)
        self.returncode = None

    def poll(self):
        return self.returncode

    def terminate(self):
        self.returncode = 0
        self._release.set()

    def kill(self):
        self.returncode = -9
        self._release.set()


class EndingStream:
    def __init__(self, lines: list[str]) -> None:
        self._lines = lines

    def __iter__(self):
        return iter(self._lines)


class EndingProc(FakeProc):
    def __init__(self, lines: list[str]) -> None:
        self.stdout = EndingStream(lines)
        self.returncode = None

    def poll(self):
        return self.returncode if self.returncode is not None else 0


class FakeAdb:
    def __init__(self, lines: list[str] | None = None, fail_screenshots: bool = False, end_stream: bool = False) -> None:
        self.lines = lines if lines is not None else tap_lines()
        self.fail_screenshots = fail_screenshots
        self.end_stream = end_stream
        self.procs: list[FakeProc] = []
        self.screenshot_calls = 0

    def start_getevent(self, serial: str):
        proc = EndingProc(self.lines) if self.end_stream else FakeProc(self.lines)
        self.procs.append(proc)
        return proc

    def screencap_png(self, serial: str) -> bytes:
        self.screenshot_calls += 1
        if self.fail_screenshots:
            raise RuntimeError("screencap unavailable")
        return PNG


def hierarchy_xml(inner: str) -> str:
    return (
        "<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>"
        f'<hierarchy rotation="0"><node index="0" text="" resource-id="" '
        f'class="android.widget.FrameLayout" package="com.example.app" '
        f'bounds="[0,0][1080,2400]">{inner}</node></hierarchy>'
    )


BUTTON_XML = hierarchy_xml(
    '<node index="1" text="Войти" resource-id="com.example.app:id/login_button" '
    'class="android.widget.Button" package="com.example.app" clickable="true" '
    'focusable="true" focused="false" bounds="[100,1000][980,1400]" />'
)

TWO_BUTTONS_XML = hierarchy_xml(
    '<node index="1" text="Первая" resource-id="com.example.app:id/first" '
    'class="android.widget.Button" package="com.example.app" clickable="true" '
    'focusable="true" bounds="[100,1000][500,1400]" />'
    '<node index="2" text="Вторая" resource-id="com.example.app:id/second" '
    'class="android.widget.Button" package="com.example.app" clickable="true" '
    'focusable="true" bounds="[600,1000][1000,1400]" />'
)

SCROLL_LIST_XML = hierarchy_xml(
    '<node index="1" text="Elements List" resource-id="com.example.app:id/list" '
    'class="androidx.recyclerview.widget.RecyclerView" package="com.example.app" '
    'scrollable="true" bounds="[0,0][1080,2400]" />'
)


def button_click(text: str, bounds: tuple[int, int, int, int]) -> UiEvent:
    return UiEvent(
        event_type=TYPE_VIEW_CLICKED,
        package="com.example.app",
        class_name="android.widget.Button",
        text=text,
        bounds=bounds,
        clickable=True,
    )


def field_xml(text: str) -> str:
    return hierarchy_xml(
        '<node index="1" text="' + text + '" resource-id="com.example.app:id/email" '
        'class="android.widget.EditText" package="com.example.app" clickable="true" '
        'focusable="true" focused="true" bounds="[60,1000][1020,1400]" />'
    )


def motion_line(action: str, x: float, y: float, event_time: int = 0) -> str:
    timing = f", eventTime={event_time}" if event_time else ""
    return (
        "12-18 13:50:49.000  6918  6918 I LoadTaskActivity: "
        "Событие касания экрана MotionEvent { "
        f"action={action}, actionButton=0, id[0]=0, "
        f"x[0]={x}, y[0]={y}, toolType[0]=TOOL_TYPE_FINGER, "
        f"pointerCount=1{timing} }}"
    )


def key_line(action: str, key_code: str, event_time: int) -> str:
    return (
        "12-18 14:20:15.062  6918  6918 I LoadTaskActivity: "
        "Событие физической кнопки KeyEvent { "
        f"action={action}, keyCode={key_code}, scanCode=158, "
        f"metaState=0, flags=0x8, repeatCount=0, eventTime={event_time}, "
        f"downTime={event_time}, deviceId=0, source=0x101 }}"
    )


def screen_xml(title: str) -> str:
    return hierarchy_xml(
        '<node index="1" text="' + title + '" resource-id="com.example.app:id/title" '
        'class="android.widget.TextView" package="com.example.app" '
        'bounds="[40,100][900,180]" />'
        '<node index="2" text="Далее" resource-id="com.example.app:id/next_button" '
        'class="android.widget.Button" package="com.example.app" clickable="true" '
        'focusable="true" bounds="[100,1000][980,1400]" />'
    )


class UiFakeAdb(FakeAdb):
    def __init__(self, ui_xml: str, **kwargs) -> None:
        super().__init__(**kwargs)
        self.ui_xml = ui_xml
        self.dump_calls = 0

    def dump_ui_hierarchy(self, serial: str) -> str:
        self.dump_calls += 1
        return self.ui_xml


def password_field_xml(text: str) -> str:
    return hierarchy_xml(
        '<node index="1" text="' + text + '" resource-id="com.example.app:id/password" '
        'class="android.widget.EditText" package="com.example.app" clickable="true" '
        'focusable="true" focused="true" password="true" bounds="[60,1000][1020,1400]" />'
    )


class LogcatFakeAdb(UiFakeAdb):
    def __init__(self, ui_xml: str, logcat_lines: list[str], **kwargs) -> None:
        super().__init__(ui_xml, **kwargs)
        self.logcat_lines = logcat_lines
        self.logcat_procs: list[FakeProc] = []

    def start_logcat(self, serial: str):
        proc = FakeProc(self.logcat_lines)
        self.logcat_procs.append(proc)
        return proc


class ContextFakeAdb(LogcatFakeAdb):
    def __init__(self, ui_xml: str, logcat_lines: list[str], activity: str, **kwargs) -> None:
        super().__init__(ui_xml, logcat_lines, **kwargs)
        self.activity = activity

    def get_foreground_activity(self, serial: str, package: str = "") -> str:
        return self.activity


class UiEventsFakeAdb(FakeAdb):
    def __init__(self, event_lines: list[str], **kwargs) -> None:
        super().__init__(**kwargs)
        self.event_lines = event_lines
        self.events_procs: list[FakeProc] = []

    def start_uiautomator_events(self, serial: str):
        proc = FakeProc(self.event_lines)
        self.events_procs.append(proc)
        return proc


class HybridUiFakeAdb(UiEventsFakeAdb):
    def __init__(self, ui_xml: str, event_lines: list[str], **kwargs) -> None:
        super().__init__(event_lines, **kwargs)
        self.ui_xml = ui_xml
        self.dump_calls = 0

    def dump_ui_hierarchy(self, serial: str) -> str:
        self.dump_calls += 1
        return self.ui_xml


class BrokenEventsUiFakeAdb(UiFakeAdb):
    """uiautomator events на устройстве не поддерживается."""

    def start_uiautomator_events(self, serial: str):
        raise RuntimeError("uiautomator events unavailable")


class DyingEventsUiFakeAdb(HybridUiFakeAdb):
    """Поток событий сразу завершается уже после запуска записи."""

    def start_uiautomator_events(self, serial: str):
        proc = EndingProc([])
        self.events_procs.append(proc)
        return proc


class FakeHelper:
    def __init__(self, xml_getter, enabled: bool = True) -> None:
        self.xml_getter = xml_getter
        self.enabled = enabled
        self.on_event = None
        self.on_state = None
        self.started = False
        self.stopped = False
        self.snapshot_calls = 0

    def is_service_enabled(self) -> bool:
        return self.enabled

    def start(self, on_event, on_state=None) -> None:
        self.on_event = on_event
        self.on_state = on_state
        self.started = True
        if on_state is not None:
            on_state(True)

    def stop(self) -> None:
        self.stopped = True
        if self.on_state is not None:
            self.on_state(False)

    def request_snapshot(self, timeout: float = 3.0):
        self.snapshot_calls += 1
        return self.xml_getter()


class HelperUiFakeAdb(UiFakeAdb):
    def __init__(self, ui_xml: str, helper_enabled: bool = True, **kwargs) -> None:
        super().__init__(ui_xml, **kwargs)
        self.helper = FakeHelper(lambda: self.ui_xml, enabled=helper_enabled)

    def create_helper_client(self, serial: str):
        return self.helper


class HelperLogcatUiFakeAdb(HelperUiFakeAdb):
    def __init__(self, ui_xml: str, logcat_lines: list[str], **kwargs) -> None:
        super().__init__(ui_xml, **kwargs)
        self.logcat_lines = logcat_lines

    def start_logcat(self, serial: str):
        return FakeProc(self.logcat_lines)


def wait_until(predicate, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return bool(predicate())


class RecorderTests(unittest.TestCase):
    def test_records_tap_without_automatic_screenshot_and_stops_cleanly(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = UiFakeAdb(BUTTON_XML)
            recorder = Recorder(adb, "emulator-5554", DISPLAY, TOUCH, screenshot_delay=0.01, temp_root=tmp)
            try:
                recorder.start()
                self.assertTrue(recorder.is_recording)
                self.assertTrue(wait_until(lambda: recorder.step_count() == 1))
                recorder.wait_for_screenshots(3.0)
                steps = recorder.snapshot_steps()
                self.assertEqual(len(steps), 1)
                self.assertEqual(steps[0].action, "tap")
                self.assertEqual(
                    steps[0].description,
                    "Тап: кнопка «Войти» (resource-id: com.example.app:id/login_button)",
                )
                self.assertIsNone(steps[0].screenshot_path)
                self.assertEqual(adb.screenshot_calls, 0)
                self.assertTrue(recorder.is_recording)
                self.assertIsNone(recorder.error)
                recorder.stop()
                self.assertFalse(recorder.is_recording)
                self.assertIsNone(recorder.error)
            finally:
                session_dir = recorder.session_dir
                recorder.close()
            self.assertFalse(session_dir.exists())

    def test_manual_steps_after_stop(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = UiFakeAdb(BUTTON_XML)
            recorder = Recorder(adb, "emulator-5554", DISPLAY, TOUCH, screenshot_delay=0.01, temp_root=tmp)
            try:
                recorder.start()
                self.assertTrue(wait_until(lambda: recorder.step_count() == 1))
                recorder.stop()
                step_with_shot, error = recorder.add_manual_step("Ручной шаг со скриншотом", True)
                self.assertIsNone(error)
                self.assertTrue(step_with_shot.screenshot_path)
                self.assertTrue(Path(step_with_shot.screenshot_path).is_file())
                step_without_shot, error = recorder.add_manual_step("Ручной шаг без скриншота", False)
                self.assertIsNone(error)
                self.assertIsNone(step_without_shot.screenshot_path)
                self.assertEqual(recorder.step_count(), 3)
                with self.assertRaises(ValueError):
                    recorder.add_manual_step("   ", True)
                step, error = recorder.attach_screenshot(0)
                self.assertIsNone(error)
                assert step is not None
                self.assertTrue(step.screenshot_path)
                self.assertTrue(Path(step.screenshot_path).is_file())
                self.assertEqual(Path(step.screenshot_path).read_bytes(), PNG)

                edited = recorder.edit_step(1, "  Исправленный ручной шаг  ")
                self.assertEqual(edited.description, "Исправленный ручной шаг")
                self.assertEqual(edited.custom_description, "Исправленный ручной шаг")
                self.assertEqual(
                    recorder.snapshot_steps()[1].description,
                    "Исправленный ручной шаг",
                )
                with self.assertRaises(ValueError):
                    recorder.edit_step(1, "   ")
                with self.assertRaises(IndexError):
                    recorder.edit_step(99, "Нет такого шага")

                deleted = recorder.delete_step(1)
                self.assertEqual(deleted.description, "Исправленный ручной шаг")
                self.assertEqual(recorder.step_count(), 2)
                with self.assertRaises(IndexError):
                    recorder.delete_step(99)
            finally:
                recorder.close()

    def test_screenshot_failure_keeps_step(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = UiFakeAdb(BUTTON_XML, fail_screenshots=True)
            recorder = Recorder(adb, "emulator-5554", DISPLAY, TOUCH, screenshot_delay=0.01, temp_root=tmp)
            try:
                recorder.start()
                self.assertTrue(wait_until(lambda: recorder.step_count() == 1))
                recorder.wait_for_screenshots(3.0)
                steps = recorder.snapshot_steps()
                self.assertEqual(len(steps), 1)
                self.assertEqual(steps[0].action, "tap")
                self.assertIsNone(steps[0].screenshot_path)
                self.assertIsNone(recorder.last_screenshot_error)
                step, error = recorder.attach_screenshot(0)
                self.assertIn("screencap unavailable", error or "")
                self.assertIsNone(step.screenshot_path if step else None)
                self.assertIsNotNone(recorder.last_screenshot_error)
                step, error = recorder.add_manual_step("Ручной шаг", True)
                self.assertIn("screencap unavailable", error or "")
                self.assertIsNone(step.screenshot_path)
            finally:
                recorder.close()

    def test_unexpected_stream_end_sets_error(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = FakeAdb(end_stream=True)
            recorder = Recorder(adb, "emulator-5554", DISPLAY, TOUCH, screenshot_delay=0.01, temp_root=tmp)
            try:
                recorder.start()
                self.assertTrue(wait_until(lambda: recorder.error is not None))
                self.assertIn("Поток событий getevent завершился", recorder.error or "")
                self.assertFalse(recorder.is_recording)
            finally:
                recorder.close()

    def test_close_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            recorder = Recorder(FakeAdb(), "emulator-5554", DISPLAY, TOUCH, screenshot_delay=0.01, temp_root=tmp)
            recorder.start()
            recorder.close()
            recorder.close()
            with self.assertRaises(RuntimeError):
                recorder.add_manual_step("after close", False)
            with self.assertRaises(RuntimeError):
                recorder.start()

    def test_coordinate_only_touches_are_recorded_only_as_raw_steps(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = FakeAdb()
            recorder = Recorder(adb, "emulator-5554", DISPLAY, TOUCH, screenshot_delay=0.01, temp_root=tmp)
            try:
                recorder.start()
                self.assertTrue(wait_until(lambda: recorder.step_count() == 1))
                step = recorder.snapshot_steps()[0]
                self.assertEqual(step.action, "tap")
                self.assertEqual(step.description, "Тап: (540, 1200)")
                self.assertIsNone(step.element)
                self.assertTrue(step.raw_only)
            finally:
                recorder.close()

    def test_tap_description_uses_ui_element_instead_of_coordinates(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = UiFakeAdb(BUTTON_XML)
            recorder = Recorder(
                adb,
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
                ui_poll_interval=0.03,
            )
            try:
                recorder.start()
                self.assertTrue(
                    wait_until(
                        lambda: recorder.step_count() == 1
                        and "Войти" in recorder.snapshot_steps()[0].description
                    )
                )
                step = recorder.snapshot_steps()[0]
                self.assertEqual(step.action, "tap")
                self.assertEqual(
                    step.description,
                    "Тап: кнопка «Войти» (resource-id: com.example.app:id/login_button)",
                )
                self.assertNotIn("(540, 1200)", step.description)
                self.assertIsNotNone(step.element)
                self.assertGreater(adb.dump_calls, 0)
            finally:
                recorder.close()

    def test_ui_text_change_is_recorded_as_input_step(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = UiFakeAdb(field_xml(""))
            recorder = Recorder(
                adb,
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
                ui_poll_interval=0.03,
            )
            try:
                recorder.start()
                self.assertTrue(wait_until(lambda: recorder._inputs_initialized))
                adb.ui_xml = field_xml("hello")
                self.assertTrue(
                    wait_until(
                        lambda: any(
                            step.action == "input" and step.input_text == "hello"
                            for step in recorder.snapshot_steps()
                        )
                    )
                )
                inputs = [
                    step for step in recorder.snapshot_steps() if step.action == "input"
                ]
                self.assertEqual(len(inputs), 1)
                taps = [
                    step for step in recorder.snapshot_steps() if step.action == "tap"
                ]
                self.assertEqual(len(taps), 1)
                self.assertTrue(taps[0].raw_only)
                self.assertFalse(inputs[0].raw_only)
                self.assertIn("Ввод текста в поле «", inputs[0].description)
                self.assertIn("«hello»", inputs[0].description)
                self.assertIn("com.example.app:id/email", inputs[0].description)
            finally:
                recorder.close()

    def test_step_contains_screen_title_and_activity(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = ContextFakeAdb(
                screen_xml("Вход"),
                [],
                "com.example.app/.LoginActivity",
            )
            recorder = Recorder(
                adb,
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
                ui_poll_interval=0.03,
            )
            try:
                recorder.start()
                self.assertTrue(wait_until(lambda: recorder.step_count() == 1))
                step = recorder.snapshot_steps()[0]
                self.assertEqual(step.screen_title, "Вход")
                self.assertEqual(step.activity, "com.example.app/.LoginActivity")
                self.assertFalse(step.raw_only)
            finally:
                recorder.close()

    def test_step_result_detects_opened_screen(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = UiFakeAdb(screen_xml("Вход"))
            recorder = Recorder(
                adb,
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.2,
                temp_root=tmp,
                package="com.example.app",
                ui_poll_interval=5.0,
            )
            try:
                recorder.start()
                self.assertTrue(wait_until(lambda: recorder.step_count() == 1))
                adb.ui_xml = screen_xml("Главная")
                self.assertTrue(
                    wait_until(
                        lambda: "Главная"
                        in recorder.snapshot_steps()[0].result
                    )
                )
                self.assertIn("открылся экран", recorder.snapshot_steps()[0].result)
            finally:
                recorder.close()

    def test_screen_change_is_not_attributed_to_earlier_step(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = UiFakeAdb(screen_xml("Вход"), lines=two_tap_lines())
            recorder = Recorder(
                adb,
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.3,
                temp_root=tmp,
                package="com.example.app",
                ui_poll_interval=5.0,
            )
            try:
                recorder.start()
                self.assertTrue(wait_until(lambda: recorder.step_count() == 2))
                adb.ui_xml = screen_xml("Главная")
                self.assertTrue(
                    wait_until(
                        lambda: "Главная"
                        in recorder.snapshot_steps()[1].result
                    )
                )
                first, second = recorder.snapshot_steps()
                self.assertEqual(first.result, "")
                self.assertIn("открылся экран «Главная»", second.result)
            finally:
                recorder.close()

    def test_logcat_errors_are_not_added_as_steps(self) -> None:
        lines = [
            "12-15 11:00:00.000  100  200 D FragmentManager: show LoginFragment\n",
            "12-15 11:00:01.000  100  200 E MyApp: Что-то пошло не так\n",
        ]
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = ContextFakeAdb(
                screen_xml("Вход"),
                lines,
                "com.example.app/.LoginActivity",
            )
            recorder = Recorder(
                adb,
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
                ui_poll_interval=0.03,
            )
            try:
                recorder.start()
                self.assertTrue(
                    wait_until(
                        lambda: recorder.logcat_path is not None
                        and "Что-то пошло не так"
                        in recorder.logcat_path.read_text(encoding="utf-8")
                    )
                )
                time.sleep(0.1)
                steps = recorder.snapshot_steps()
                self.assertFalse(
                    any(step.action == "log_error" for step in steps)
                )
                self.assertFalse(
                    any("Что-то пошло не так" in step.description for step in steps)
                )
                self.assertTrue(
                    wait_until(
                        lambda: recorder._tracker.context().fragment == "LoginFragment"
                    )
                )
            finally:
                recorder.close()

    def test_hardware_keyboard_text_is_recorded_and_merged(self) -> None:
        lines = [
            ev("EV_KEY", "KEY_H", 1, 1.0),
            ev("EV_KEY", "KEY_I", 1, 1.1),
        ]
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = UiFakeAdb(field_xml("hi"), lines=lines)
            recorder = Recorder(
                adb,
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
                ui_poll_interval=0.03,
            )
            try:
                recorder.start()
                self.assertTrue(
                    wait_until(
                        lambda: any(
                            step.action == "input" and step.input_text == "hi"
                            for step in recorder.snapshot_steps()
                        )
                    )
                )
                inputs = [
                    step for step in recorder.snapshot_steps() if step.action == "input"
                ]
                self.assertEqual(len(inputs), 1)
                self.assertTrue(inputs[0].description.startswith("Ввод текста"))
                self.assertIn("«hi»", inputs[0].description)
                self.assertFalse(
                    any(step.action in ("tap", "key") for step in recorder.snapshot_steps())
                )
            finally:
                recorder.close()

    def test_keyboard_taps_are_not_recorded_as_steps(self) -> None:
        keyboard_xml = hierarchy_xml(
            '<node index="1" text="q" resource-id="com.google.android.inputmethod.latin:id/key" '
            'class="android.widget.Button" package="com.google.android.inputmethod.latin" '
            'clickable="true" focusable="true" bounds="[60,1000][1020,1400]" />'
        )
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = UiFakeAdb(keyboard_xml)
            recorder = Recorder(
                adb,
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
                ui_poll_interval=0.03,
            )
            try:
                recorder.start()
                self.assertTrue(wait_until(lambda: adb.dump_calls >= 2))
                time.sleep(0.15)
                self.assertEqual(recorder.snapshot_steps(), [])
                self.assertTrue(wait_until(lambda: adb.screenshot_calls == 0))
            finally:
                recorder.close()

    def test_password_value_is_recorded_without_masking(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = UiFakeAdb(password_field_xml(""))
            recorder = Recorder(
                adb,
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
                ui_poll_interval=0.03,
            )
            try:
                recorder.start()
                self.assertTrue(wait_until(lambda: recorder._inputs_initialized))
                adb.ui_xml = password_field_xml("secret")
                self.assertTrue(
                    wait_until(
                        lambda: any(
                            step.action == "input" and step.input_text == "secret"
                            for step in recorder.snapshot_steps()
                        )
                    )
                )
                step = next(
                    step for step in recorder.snapshot_steps() if step.action == "input"
                )
                self.assertIn("secret", step.description)
                self.assertNotIn("•", step.description)
                self.assertIn("password", step.description)
            finally:
                recorder.close()

    def test_password_value_from_hardware_keys_is_shown_when_ui_is_masked(self) -> None:
        lines = [
            ev("EV_KEY", "KEY_2", 1, 1.0),
            ev("EV_KEY", "KEY_2", 1, 1.1),
        ]
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = UiFakeAdb(password_field_xml("••"), lines=lines)
            recorder = Recorder(
                adb,
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
                ui_poll_interval=0.03,
            )
            try:
                recorder.start()
                self.assertTrue(
                    wait_until(
                        lambda: any(
                            step.action == "input" and step.input_text == "22"
                            for step in recorder.snapshot_steps()
                        )
                    )
                )
                step = next(
                    step for step in recorder.snapshot_steps() if step.action == "input"
                )
                self.assertIn("«22»", step.description)
                self.assertNotIn("•", step.description)
                self.assertIn("Пароль", step.description)
            finally:
                recorder.close()

    def test_masked_password_ui_changes_are_ignored(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = UiFakeAdb(password_field_xml(""))
            recorder = Recorder(
                adb,
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
                ui_poll_interval=0.03,
            )
            try:
                recorder.start()
                self.assertTrue(wait_until(lambda: recorder._inputs_initialized))
                adb.ui_xml = password_field_xml("••••")
                time.sleep(0.15)
                self.assertFalse(
                    any(step.action == "input" for step in recorder.snapshot_steps())
                )
            finally:
                recorder.close()

    def test_logcat_is_captured_from_recording_start(self) -> None:
        lines = ["12-15 11:00:00.000  100  200 I TestApp: logcat from start\n"]
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = LogcatFakeAdb(BUTTON_XML, lines)
            recorder = Recorder(
                adb,
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
                ui_poll_interval=0.03,
            )
            try:
                recorder.start()
                self.assertTrue(
                    wait_until(
                        lambda: recorder.logcat_path is not None
                        and "logcat from start"
                        in recorder.logcat_path.read_text(encoding="utf-8")
                    )
                )
                recorder.stop()
                self.assertIsNotNone(recorder.logcat_path)
                text = recorder.logcat_path.read_text(encoding="utf-8")
                self.assertIn("logcat from start", text)
                self.assertEqual(len(adb.logcat_procs), 1)
            finally:
                recorder.close()

    def test_logcat_buffer_is_flushed_on_stop(self) -> None:
        line = motion_line("ACTION_DOWN", 100, 500, 1000)
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = LogcatFakeAdb(BUTTON_XML, [line])
            recorder = Recorder(
                adb,
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
                ui_poll_interval=0.03,
            )
            try:
                with patch(
                    "android_test_helper.recorder._LOGCAT_FLUSH_INTERVAL", 60.0
                ):
                    recorder.start()
                    self.assertTrue(wait_until(lambda: recorder._touch_log_seen))
                    self.assertIsNotNone(recorder.logcat_path)
                    self.assertNotIn(
                        "ACTION_DOWN",
                        recorder.logcat_path.read_text(encoding="utf-8"),
                    )
                    recorder.stop()
                self.assertIsNotNone(recorder.logcat_path)
                self.assertIn(
                    "ACTION_DOWN",
                    recorder.logcat_path.read_text(encoding="utf-8"),
                )
            finally:
                recorder.close()

    def test_diagnostics_counts_expired_results_and_resets_on_start(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            recorder = Recorder(
                FakeAdb(lines=[]),
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
            )
            try:
                recorder._count("helper_clicks_without_touch", 2)
                self.assertEqual(
                    recorder.diagnostics["helper_clicks_without_touch"], 2
                )
                recorder.start()
                self.assertEqual(
                    recorder.diagnostics["helper_clicks_without_touch"], 0
                )

                recorder._pending_event_results.append(
                    (time.monotonic() - 3.0, "старый результат")
                )
                step = Step("tap", "Тап")
                recorder._apply_pending_event_result(step)
                self.assertEqual(step.result, "")
                self.assertEqual(
                    recorder.diagnostics["pending_results_expired"], 1
                )
                self.assertIn(
                    "Просроченные отложенные результаты: 1",
                    recorder.diagnostics_text(),
                )
            finally:
                recorder.close()

    def test_events_mode_enriches_tap_from_accessibility_event(self) -> None:
        click_event = (
            "12-15 13:52:25.123 EventType: TYPE_VIEW_CLICKED; EventTime: 185419; "
            "PackageName: com.example.app; MovementGranularity: 0; Action: 0; "
            "[ ClassName: android.widget.Button; Text: [Войти]; "
            "ContentDescription: null; IsEnabled: true; IsPassword: false; ]"
        )
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = UiEventsFakeAdb([click_event])
            recorder = Recorder(
                adb,
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
                ui_mode="events",
            )
            try:
                recorder.start()
                self.assertTrue(
                    wait_until(
                        lambda: recorder.step_count() == 1
                        and "Войти" in recorder.snapshot_steps()[0].description
                    )
                )
                step = recorder.snapshot_steps()[0]
                self.assertEqual(step.action, "tap")
                self.assertFalse(step.raw_only)
                self.assertIsNotNone(step.element)
                self.assertIn("кнопка «Войти»", step.description)
                self.assertEqual(humanize_step(step), "Нажал на кнопку «Войти»")
            finally:
                recorder.close()

    def test_events_mode_records_text_changed_without_ui_dump(self) -> None:
        focus_event = (
            "12-15 13:52:25.400 EventType: TYPE_VIEW_FOCUSED; EventTime: 10; "
            "PackageName: com.example.app; [ ClassName: android.widget.EditText; "
            "Text: []; ContentDescription: Пароль; IsEnabled: true; "
            "IsPassword: true; ]"
        )
        text_event = (
            "12-15 13:52:25.500 EventType: TYPE_VIEW_TEXT_CHANGED; EventTime: 11; "
            "PackageName: com.example.app; [ ClassName: android.widget.EditText; "
            "Text: [22]; ContentDescription: Пароль; IsEnabled: true; "
            "IsPassword: true; ]"
        )
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = UiEventsFakeAdb([focus_event, text_event], lines=[])
            recorder = Recorder(
                adb,
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
                ui_mode="events",
            )
            try:
                recorder.start()
                self.assertTrue(
                    wait_until(
                        lambda: any(
                            step.action == "input" and step.input_text == "22"
                            for step in recorder.snapshot_steps()
                        )
                    )
                )
                step = next(
                    step for step in recorder.snapshot_steps() if step.action == "input"
                )
                self.assertIn("Пароль", step.description)
                self.assertIn("«22»", step.description)
                self.assertEqual(
                    humanize_step(step),
                    "В поле «Пароль» ввел значение «22»",
                )
            finally:
                recorder.close()

    def test_events_mode_reconstructs_password_from_ime_keys(self) -> None:
        focus_event = (
            "12-15 13:52:25.400 EventType: TYPE_VIEW_FOCUSED; EventTime: 10; "
            "PackageName: com.example.app; [ ClassName: android.widget.EditText; "
            "Text: []; ContentDescription: Пароль; IsEnabled: true; "
            "IsPassword: true; ]"
        )
        key_event = (
            "12-15 13:52:25.500 EventType: TYPE_VIEW_CLICKED; EventTime: 11; "
            "PackageName: com.google.android.inputmethod.latin; "
            "[ ClassName: android.widget.Button; Text: [2]; "
            "ContentDescription: 2; IsEnabled: true; IsPassword: false; ]"
        )
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = UiEventsFakeAdb([focus_event, key_event, key_event], lines=[])
            recorder = Recorder(
                adb,
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
                ui_mode="events",
            )
            try:
                recorder.start()
                self.assertTrue(
                    wait_until(
                        lambda: any(
                            step.action == "input" and step.input_text == "22"
                            for step in recorder.snapshot_steps()
                        )
                    )
                )
                step = next(
                    step for step in recorder.snapshot_steps() if step.action == "input"
                )
                self.assertEqual(step.input_text, "22")
                self.assertEqual(
                    humanize_step(step),
                    "В поле «Пароль» ввел значение «22»",
                )
                self.assertNotIn("•", step.description)
            finally:
                recorder.close()

    def test_events_mode_ignores_masked_password_text(self) -> None:
        focus_event = (
            "12-15 13:52:25.400 EventType: TYPE_VIEW_FOCUSED; EventTime: 10; "
            "PackageName: com.example.app; [ ClassName: android.widget.EditText; "
            "Text: []; ContentDescription: Пароль; IsEnabled: true; "
            "IsPassword: true; ]"
        )
        masked_event = (
            "12-15 13:52:25.500 EventType: TYPE_VIEW_TEXT_CHANGED; EventTime: 11; "
            "PackageName: com.example.app; [ ClassName: android.widget.EditText; "
            "Text: [•u]; ContentDescription: Пароль; IsEnabled: true; "
            "IsPassword: true; ]"
        )
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = UiEventsFakeAdb([focus_event, masked_event], lines=[])
            recorder = Recorder(
                adb,
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
                ui_mode="events",
            )
            try:
                recorder.start()
                self.assertTrue(
                    wait_until(
                        lambda: recorder._tracker is not None
                        and len(adb.events_procs) == 1
                    )
                )
                time.sleep(0.15)
                self.assertFalse(
                    any(step.action == "input" for step in recorder.snapshot_steps())
                )
            finally:
                recorder.close()

    def test_input_is_merged_across_repeated_field_taps(self) -> None:
        element = UiElement(
            package="com.example.app",
            class_name="android.widget.EditText",
            content_desc="Количество",
            resource_id="com.example.app:id/qty",
            bounds=(0, 0, 100, 100),
            clickable=True,
        )
        key = ui_field_key(element)
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            recorder = Recorder(
                FakeAdb(),
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
            )
            try:
                with recorder._step_lock:
                    recorder._steps.append(
                        Step("tap", "Тап", element=element)
                    )
                    recorder._record_input_locked("EU", element, key)
                    recorder._steps.append(
                        Step("tap", "Тап", element=element)
                    )
                    recorder._record_input_locked("EUR-00", element, key)
                steps = recorder.snapshot_steps()
                inputs = [step for step in steps if step.action == "input"]
                self.assertEqual(len(inputs), 1)
                self.assertEqual(inputs[0].input_text, "EUR-00")
                taps = [step for step in steps if step.action == "tap"]
                self.assertTrue(all(step.raw_only for step in taps))
            finally:
                recorder.close()

    def test_programmatic_field_clear_is_not_recorded_as_step(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = UiFakeAdb(field_xml(""))
            recorder = Recorder(
                adb,
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
                ui_poll_interval=0.03,
            )
            try:
                recorder.start()
                self.assertTrue(wait_until(lambda: recorder._inputs_initialized))
                adb.ui_xml = field_xml("EU")
                self.assertTrue(
                    wait_until(
                        lambda: any(
                            step.action == "input" and step.input_text == "EU"
                            for step in recorder.snapshot_steps()
                        )
                    )
                )
                adb.ui_xml = field_xml("")
                time.sleep(0.15)
                steps = recorder.snapshot_steps()
                inputs = [step for step in steps if step.action == "input"]
                self.assertEqual(len(inputs), 1)
                self.assertEqual(inputs[0].input_text, "EU")
                self.assertFalse(
                    any("Очистил" in humanize_step(step) for step in steps)
                )
            finally:
                recorder.close()

    def test_events_mode_ignores_programmatic_field_clear(self) -> None:
        focus_event = (
            "12-15 13:52:25.200 EventType: TYPE_VIEW_FOCUSED; EventTime: 2; "
            "PackageName: com.example.app; [ ClassName: android.widget.EditText; "
            "Text: []; ContentDescription: bottom panel; IsEnabled: true; "
            "IsPassword: false; ]"
        )
        text_event = (
            "12-15 13:52:25.300 EventType: TYPE_VIEW_TEXT_CHANGED; EventTime: 3; "
            "PackageName: com.example.app; [ ClassName: android.widget.EditText; "
            "Text: [EU]; ContentDescription: bottom panel; IsEnabled: true; "
            "IsPassword: false; ]"
        )
        clear_event = (
            "12-15 13:52:25.400 EventType: TYPE_VIEW_TEXT_CHANGED; EventTime: 4; "
            "PackageName: com.example.app; [ ClassName: android.widget.EditText; "
            "Text: []; ContentDescription: bottom panel; IsEnabled: true; "
            "IsPassword: false; ]"
        )
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            recorder = Recorder(
                FakeAdb(lines=[]),
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
                ui_mode="events",
            )
            try:
                for line in (focus_event, text_event, clear_event):
                    recorder._handle_ui_event_line(line)
                steps = recorder.snapshot_steps()
                inputs = [step for step in steps if step.action == "input"]
                self.assertEqual(len(inputs), 1)
                self.assertEqual(inputs[0].input_text, "EU")
                self.assertEqual(
                    humanize_step(inputs[0]),
                    "В поле «Нижняя панель» ввел значение «EU»",
                )
                self.assertFalse(
                    any("Очистил" in humanize_step(step) for step in steps)
                )
            finally:
                recorder.close()

    def test_field_hint_is_captured_from_pre_input_text(self) -> None:
        source = UiElement(
            package="com.example.app",
            class_name="android.widget.EditText",
            resource_id="com.example.app:id/qty",
            text="Введите количество",
            bounds=(0, 0, 100, 100),
            clickable=True,
        )
        target = UiElement(
            package="com.example.app",
            class_name="android.widget.EditText",
            resource_id="com.example.app:id/qty",
            text="EU",
            bounds=(0, 0, 100, 100),
            clickable=True,
        )
        key = ui_field_key(source)
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            recorder = Recorder(
                FakeAdb(),
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
            )
            try:
                with recorder._step_lock:
                    recorder._steps.append(Step("tap", "Тап", element=source))
                    recorder._record_input_locked("EU", target, key)
                step = next(
                    step
                    for step in recorder.snapshot_steps()
                    if step.action == "input"
                )
                self.assertEqual(step.element.hint, "Введите количество")
                self.assertEqual(
                    humanize_step(step),
                    "В поле «Введите количество» ввел значение «EU»",
                )
            finally:
                recorder.close()

    def test_text_after_button_is_merged_into_previous_input(self) -> None:
        element = UiElement(
            package="com.example.app",
            class_name="android.widget.EditText",
            resource_id="com.example.app:id/qty",
            bounds=(0, 0, 100, 100),
            clickable=True,
        )
        button = UiElement(
            package="com.example.app",
            class_name="android.widget.Button",
            text="INPUT",
            bounds=(0, 100, 100, 200),
            clickable=True,
        )
        key = ui_field_key(element)
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            recorder = Recorder(
                FakeAdb(),
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
            )
            try:
                with recorder._step_lock:
                    recorder._steps.append(
                        Step(
                            "input",
                            "Ввод",
                            element=element,
                            input_text="EUR-000002",
                            input_field=key,
                        )
                    )
                    recorder._steps.append(Step("tap", "Тап", element=button))
                    recorder._record_input_locked(
                        "EUR-00000213", element, key
                    )
                steps = recorder.snapshot_steps()
                inputs = [step for step in steps if step.action == "input"]
                self.assertEqual(len(inputs), 1)
                self.assertEqual(inputs[0].input_text, "EUR-00000213")
                actions = [step.action for step in steps]
                self.assertEqual(actions, ["input", "tap"])
            finally:
                recorder.close()

    def test_input_merges_across_long_pause_and_key_change(self) -> None:
        element = UiElement(
            package="com.example.app",
            class_name="android.widget.EditText",
            bounds=(0, 0, 100, 100),
            clickable=True,
        )
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            recorder = Recorder(
                FakeAdb(),
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
                ui_mode="events",
            )
            try:
                from datetime import timedelta
                from android_test_helper.models import now_local

                old = now_local() - timedelta(seconds=20)
                with recorder._step_lock:
                    recorder._steps.append(
                        Step(
                            "input",
                            "Ввод",
                            timestamp=old,
                            element=element,
                            input_text="Eur",
                            input_field="event-old-key",
                        )
                    )
                    recorder._steps.append(
                        Step("tap", "Тап", element=element, raw_only=True)
                    )
                    recorder._record_input_locked(
                        "Eur-000213", element, "event-new-key"
                    )
                steps = recorder.snapshot_steps()
                inputs = [step for step in steps if step.action == "input"]
                self.assertEqual(len(inputs), 1)
                self.assertEqual(inputs[0].input_text, "Eur-000213")
            finally:
                recorder.close()

    def test_events_mode_uses_button_bottom_panel_mode(self) -> None:
        button_event = (
            "12-15 13:52:25.100 EventType: TYPE_VIEW_FOCUSED; EventTime: 1; "
            "PackageName: com.example.app; [ ClassName: android.widget.Button; "
            "Text: [SelectList]; ContentDescription: null; IsEnabled: true; "
            "IsPassword: false; ]"
        )
        focus_event = (
            "12-15 13:52:25.200 EventType: TYPE_VIEW_FOCUSED; EventTime: 2; "
            "PackageName: com.example.app; [ ClassName: android.widget.EditText; "
            "Text: []; ContentDescription: Поле; IsEnabled: true; "
            "IsPassword: false; ]"
        )
        text_event = (
            "12-15 13:52:25.300 EventType: TYPE_VIEW_TEXT_CHANGED; EventTime: 3; "
            "PackageName: com.example.app; [ ClassName: android.widget.EditText; "
            "Text: [EU]; ContentDescription: Поле; IsEnabled: true; "
            "IsPassword: false; ]"
        )
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            recorder = Recorder(
                FakeAdb(),
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
                ui_mode="events",
            )
            try:
                for line in (button_event, focus_event, text_event):
                    recorder._handle_ui_event_line(line)
                step = next(
                    step
                    for step in recorder.snapshot_steps()
                    if step.action == "input"
                )
                self.assertEqual(step.element.mode_text, "SelectList")
                self.assertEqual(
                    humanize_step(step),
                    "В поле «Поле» (режим: список) ввел значение «EU»",
                )
            finally:
                recorder.close()

    def test_events_mode_preserves_hint_when_focus_event_has_empty_text(self) -> None:
        focus_with_hint = (
            "12-15 13:52:25.200 EventType: TYPE_VIEW_FOCUSED; EventTime: 2; "
            "PackageName: com.example.app; [ ClassName: android.widget.EditText; "
            "Text: [Введите кол-во]; ContentDescription: null; IsEnabled: true; "
            "IsPassword: false; ]"
        )
        focus_empty = (
            "12-15 13:52:25.250 EventType: TYPE_VIEW_FOCUSED; EventTime: 3; "
            "PackageName: com.example.app; [ ClassName: android.widget.EditText; "
            "Text: []; ContentDescription: null; IsEnabled: true; "
            "IsPassword: false; ]"
        )
        text_event = (
            "12-15 13:52:25.300 EventType: TYPE_VIEW_TEXT_CHANGED; EventTime: 4; "
            "PackageName: com.example.app; [ ClassName: android.widget.EditText; "
            "Text: [EU]; ContentDescription: null; IsEnabled: true; "
            "IsPassword: false; ]"
        )
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            recorder = Recorder(
                FakeAdb(),
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
                ui_mode="events",
            )
            try:
                for line in (focus_with_hint, focus_empty, text_event):
                    recorder._handle_ui_event_line(line)
                step = next(
                    step
                    for step in recorder.snapshot_steps()
                    if step.action == "input"
                )
                self.assertEqual(step.element.hint, "Введите кол-во")
                self.assertEqual(
                    humanize_step(step),
                    "В поле «Введите кол-во» ввел значение «EU»",
                )
            finally:
                recorder.close()

    def test_events_mode_tracks_hint_text_events(self) -> None:
        focus_event = (
            "12-15 13:52:25.200 EventType: TYPE_VIEW_FOCUSED; EventTime: 2; "
            "PackageName: com.example.app; [ ClassName: android.widget.EditText; "
            "Text: []; ContentDescription: null; IsEnabled: true; "
            "IsPassword: false; ]"
        )
        hint_event = (
            "12-15 13:52:25.250 EventType: TYPE_WINDOW_CONTENT_CHANGED; EventTime: 3; "
            "PackageName: com.example.app; [ ClassName: android.widget.TextView; "
            "Text: [Введите объект хранения]; ContentDescription: null; "
            "IsEnabled: true; IsPassword: false; ]"
        )
        text_event = (
            "12-15 13:52:25.300 EventType: TYPE_VIEW_TEXT_CHANGED; EventTime: 4; "
            "PackageName: com.example.app; [ ClassName: android.widget.EditText; "
            "Text: [EU]; ContentDescription: null; IsEnabled: true; "
            "IsPassword: false; ]"
        )
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            recorder = Recorder(
                FakeAdb(),
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
                ui_mode="events",
            )
            try:
                for line in (focus_event, hint_event, text_event):
                    recorder._handle_ui_event_line(line)
                step = next(
                    step
                    for step in recorder.snapshot_steps()
                    if step.action == "input"
                )
                self.assertEqual(step.element.hint, "Введите объект хранения")
                self.assertIn(
                    "В поле «Введите объект хранения»",
                    humanize_step(step),
                )
            finally:
                recorder.close()

    def test_events_mode_adds_form_change_step(self) -> None:
        select_event = (
            "12-15 13:52:25.100 EventType: TYPE_VIEW_FOCUSED; EventTime: 1; "
            "PackageName: com.example.app; [ ClassName: android.widget.Button; "
            "Text: [SelectList]; ContentDescription: null; IsEnabled: true; "
            "IsPassword: false; ]"
        )
        input_event = (
            "12-15 13:52:26.100 EventType: TYPE_VIEW_FOCUSED; EventTime: 2; "
            "PackageName: com.example.app; [ ClassName: android.widget.Button; "
            "Text: [Input]; ContentDescription: null; IsEnabled: true; "
            "IsPassword: false; ]"
        )
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            recorder = Recorder(
                FakeAdb(),
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
                ui_mode="events",
            )
            recorder._recording = True
            try:
                recorder._handle_ui_event_line(select_event)
                self.assertFalse(
                    any(
                        step.action == "form_change"
                        for step in recorder.snapshot_steps()
                    )
                )
                recorder._handle_ui_event_line(input_event)
                step = next(
                    step
                    for step in recorder.snapshot_steps()
                    if step.action == "form_change"
                )
                self.assertEqual(
                    step.description,
                    "Форма изменилась: режим поля «список» → «ввод»",
                )
            finally:
                recorder.close()

    def test_events_mode_uses_initial_hierarchy_for_hints_and_mode(self) -> None:
        ui_xml = hierarchy_xml(
            '<node index="1" text="Форма" resource-id="com.example.app:id/title" '
            'class="android.widget.TextView" package="com.example.app" '
            'bounds="[40,100][900,180]" />'
            '<node index="2" text="" resource-id="com.example.app:id/editTextBottomPanel" '
            'class="android.widget.EditText" package="com.example.app" '
            'hint="Введите кол-во" bounds="[20,1000][800,1100]" />'
            '<node index="3" text="SelectList" '
            'resource-id="com.example.app:id/buttonBottomPanel" '
            'class="android.widget.Button" package="com.example.app" '
            'bounds="[820,1000][1060,1100]" />'
        )
        focus_event = (
            "12-15 13:52:25.200 EventType: TYPE_VIEW_FOCUSED; EventTime: 2; "
            "PackageName: com.example.app; [ ClassName: android.widget.EditText; "
            "Text: []; ContentDescription: null; IsEnabled: true; "
            "IsPassword: false; ]"
        )
        text_event = (
            "12-15 13:52:25.300 EventType: TYPE_VIEW_TEXT_CHANGED; EventTime: 3; "
            "PackageName: com.example.app; [ ClassName: android.widget.EditText; "
            "Text: [EU]; ContentDescription: null; IsEnabled: true; "
            "IsPassword: false; ]"
        )
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = HybridUiFakeAdb(ui_xml, [focus_event, text_event], lines=[])
            recorder = Recorder(
                adb,
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
                ui_mode="events",
            )
            try:
                recorder.start()
                self.assertTrue(
                    wait_until(
                        lambda: any(
                            step.action == "input" and step.input_text == "EU"
                            for step in recorder.snapshot_steps()
                        )
                    )
                )
                step = next(
                    step
                    for step in recorder.snapshot_steps()
                    if step.action == "input"
                )
                self.assertEqual(step.element.hint, "Введите кол-во")
                self.assertEqual(step.element.mode_text, "SelectList")
                self.assertEqual(
                    humanize_step(step),
                    "В поле «Введите кол-во» (режим: список) ввел значение «EU»",
                )
                self.assertGreaterEqual(adb.dump_calls, 1)
            finally:
                recorder.close()

    def test_auto_mode_polls_tree_without_events(self) -> None:
        click_event = (
            "12-15 13:52:25.123 EventType: TYPE_VIEW_CLICKED; EventTime: 185419; "
            "PackageName: com.example.app; MovementGranularity: 0; Action: 0; "
            "[ ClassName: android.widget.Button; Text: [Войти]; "
            "ContentDescription: null; IsEnabled: true; IsPassword: false; ]"
        )
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = HybridUiFakeAdb(BUTTON_XML, [click_event])
            recorder = Recorder(
                adb,
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
            )
            try:
                recorder.start()
                self.assertTrue(
                    wait_until(
                        lambda: recorder.step_count() == 1
                        and "кнопка «Войти»" in recorder.snapshot_steps()[0].description
                    )
                )
                step = recorder.snapshot_steps()[0]
                self.assertFalse(step.raw_only)
                self.assertEqual(humanize_step(step), "Нажал на кнопку «Войти»")
                self.assertEqual(adb.events_procs, [])
                self.assertTrue(wait_until(lambda: adb.dump_calls >= 2))
            finally:
                recorder.close()

    def test_poll_records_ui_difference_once(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = UiFakeAdb(BUTTON_XML, lines=[])
            recorder = Recorder(
                adb,
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
                ui_poll_interval=0.02,
            )
            try:
                recorder.start()
                self.assertTrue(wait_until(lambda: adb.dump_calls >= 3))
                self.assertEqual(recorder.step_count(), 0)
                adb.ui_xml = hierarchy_xml(
                    '<node text="Ошибка" resource-id="android:id/alertTitle" '
                    'class="android.widget.TextView" package="com.example.app" '
                    'bounds="[100,800][900,900]" />'
                )
                self.assertTrue(
                    wait_until(
                        lambda: any(
                            step.action == "ui_change"
                            and "диалог «Ошибка»" in step.description
                            for step in recorder.snapshot_steps()
                        )
                    )
                )
                changes = [
                    step
                    for step in recorder.snapshot_steps()
                    if step.action == "ui_change"
                ]
                self.assertEqual(len(changes), 1)
            finally:
                recorder.close()

    def test_snapshot_comparison_tracks_interaction_flags(self) -> None:
        for attribute in ("long-clickable", "scrollable", "focusable", "checkable"):
            with self.subTest(attribute=attribute):
                first = UiSnapshot.from_xml(
                    hierarchy_xml(
                        '<node index="1" text="Кнопка" '
                        'resource-id="com.example.app:id/button" '
                        'class="android.widget.Button" '
                        'package="com.example.app" clickable="true" '
                        f'{attribute}="false" bounds="[100,1000][980,1400]" />'
                    )
                )
                second = UiSnapshot.from_xml(
                    hierarchy_xml(
                        '<node index="1" text="Кнопка" '
                        'resource-id="com.example.app:id/button" '
                        'class="android.widget.Button" '
                        'package="com.example.app" clickable="true" '
                        f'{attribute}="true" bounds="[100,1000][980,1400]" />'
                    )
                )
                self.assertNotEqual(
                    Recorder._snapshot_signature(first),
                    Recorder._snapshot_signature(second),
                )

    def test_poll_merges_text_changes_into_one_input_step(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = UiFakeAdb(field_xml(""), lines=[])
            recorder = Recorder(
                adb,
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
                ui_poll_interval=0.02,
            )
            try:
                recorder.start()
                self.assertTrue(wait_until(lambda: recorder._inputs_initialized))
                for value in ("П", "Пр", "Привет"):
                    adb.ui_xml = field_xml(value)
                    self.assertTrue(
                        wait_until(
                            lambda current=value: any(
                                step.action == "input"
                                and step.input_text == current
                                for step in recorder.snapshot_steps()
                            )
                        )
                    )
                inputs = [
                    step
                    for step in recorder.snapshot_steps()
                    if step.action == "input"
                ]
                self.assertEqual(len(inputs), 1)
                self.assertEqual(inputs[0].input_text, "Привет")
            finally:
                recorder.close()

    def test_poll_records_dialog_appearing_on_form(self) -> None:
        form_xml = hierarchy_xml(
            '<node text="" hint="Email" resource-id="com.example.app:id/email" '
            'class="android.widget.EditText" package="com.example.app" '
            'bounds="[60,400][1020,500]" />'
        )
        dialog_xml = hierarchy_xml(
            '<node text="" hint="Email" resource-id="com.example.app:id/email" '
            'class="android.widget.EditText" package="com.example.app" '
            'bounds="[60,400][1020,500]" />'
            '<node text="Ошибка" resource-id="android:id/alertTitle" '
            'class="android.widget.TextView" package="com.example.app" '
            'bounds="[100,800][900,900]" />'
            '<node text="Неверный пароль" resource-id="android:id/message" '
            'class="android.widget.TextView" package="com.example.app" '
            'bounds="[100,900][900,1000]" />'
            '<node text="" hint="Повторите ввод" '
            'resource-id="com.example.app:id/retry" '
            'class="android.widget.EditText" package="com.example.app" '
            'bounds="[100,1000][900,1100]" />'
            '<node text="ОК" resource-id="android:id/button1" '
            'class="android.widget.Button" package="com.example.app" '
            'clickable="true" bounds="[700,1200][900,1300]" />'
        )
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = UiFakeAdb(form_xml, lines=[])
            recorder = Recorder(
                adb,
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
                ui_poll_interval=0.02,
            )
            try:
                recorder.start()
                self.assertTrue(wait_until(lambda: recorder._inputs_initialized))
                adb.ui_xml = dialog_xml
                self.assertTrue(
                    wait_until(
                        lambda: any(
                            step.action == "ui_change"
                            and step.description
                            == "Открылся диалог «Ошибка»; "
                            "появилось сообщение «Неверный пароль»"
                            for step in recorder.snapshot_steps()
                        )
                    )
                )
            finally:
                recorder.close()

    def test_auto_mode_ignores_broken_events_stream(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = BrokenEventsUiFakeAdb(BUTTON_XML)
            recorder = Recorder(
                adb,
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
            )
            try:
                recorder.start()
                self.assertTrue(
                    wait_until(
                        lambda: recorder.step_count() == 1
                        and "кнопка «Войти»" in recorder.snapshot_steps()[0].description
                    )
                )
                step = recorder.snapshot_steps()[0]
                self.assertFalse(step.raw_only)
                self.assertGreaterEqual(adb.dump_calls, 1)
            finally:
                recorder.close()

    def test_events_mode_switches_to_tree_when_event_stream_ends(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = DyingEventsUiFakeAdb(BUTTON_XML, [])
            recorder = Recorder(
                adb,
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
                ui_mode="events",
            )
            try:
                recorder.start()
                self.assertTrue(wait_until(lambda: recorder._ui_enabled))
                self.assertTrue(
                    wait_until(
                        lambda: recorder.step_count() == 1
                        and "кнопка «Войти»" in recorder.snapshot_steps()[0].description
                    )
                )
                self.assertFalse(recorder.snapshot_steps()[0].raw_only)
            finally:
                recorder.close()

    def test_helper_snapshots_replace_uiautomator_dump(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = HelperUiFakeAdb(BUTTON_XML, lines=[])
            recorder = Recorder(
                adb,
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
                ui_poll_interval=0.02,
            )
            try:
                recorder.start()
                self.assertTrue(
                    wait_until(lambda: adb.helper.snapshot_calls >= 2)
                )
                self.assertEqual(adb.dump_calls, 0)
                self.assertTrue(recorder._helper_active)
            finally:
                recorder.close()

    def test_helper_click_creates_user_step_without_getevent(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = HelperUiFakeAdb(BUTTON_XML, lines=[])
            recorder = Recorder(
                adb,
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
            )
            try:
                recorder.start()
                adb.helper.on_event(
                    UiEvent(
                        event_type=TYPE_VIEW_CLICKED,
                        package="com.example.app",
                        class_name="android.widget.Button",
                        text="Войти",
                        resource_id="com.example.app:id/login_button",
                        bounds=(100, 1000, 980, 1400),
                        clickable=True,
                    )
                )
                self.assertTrue(
                    wait_until(
                        lambda: recorder.step_count() == 1
                        and "кнопка «Войти»"
                        in recorder.snapshot_steps()[0].description
                    )
                )
                step = recorder.snapshot_steps()[0]
                self.assertFalse(step.raw_only)
                self.assertIn(
                    "resource-id: com.example.app:id/login_button",
                    step.description,
                )
            finally:
                recorder.close()

    def test_helper_click_does_not_duplicate_getevent_tap(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = HelperUiFakeAdb(BUTTON_XML)
            recorder = Recorder(
                adb,
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
            )
            try:
                recorder.start()
                self.assertTrue(wait_until(lambda: recorder.step_count() == 1))
                adb.helper.on_event(
                    UiEvent(
                        event_type=TYPE_VIEW_CLICKED,
                        package="com.example.app",
                        class_name="android.widget.Button",
                        text="Войти",
                        resource_id="com.example.app:id/login_button",
                        bounds=(100, 1000, 980, 1400),
                        clickable=True,
                    )
                )
                time.sleep(0.3)
                self.assertEqual(recorder.step_count(), 1)
                self.assertIn("кнопка «Войти»", recorder.snapshot_steps()[0].description)
            finally:
                recorder.close()

    def test_duplicate_helper_clicks_for_list_item_are_merged(self) -> None:
        row_click = UiEvent(
            event_type=TYPE_VIEW_CLICKED,
            package="com.example.app",
            class_name="android.view.ViewGroup",
            content_desc="Регламент",
            bounds=(10, 300, 500, 400),
            clickable=True,
            event_time=7000,
        )
        child_click = UiEvent(
            event_type=TYPE_VIEW_CLICKED,
            package="com.example.app",
            class_name="android.view.ViewGroup",
            text="Регламент",
            bounds=(20, 310, 300, 390),
            clickable=True,
            event_time=7001,
        )
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            recorder = Recorder(
                FakeAdb(lines=[]),
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
            )
            try:
                recorder._handle_click_event(
                    row_click, time.monotonic(), from_helper=True
                )
                recorder._handle_click_event(
                    child_click, time.monotonic(), from_helper=True
                )
                recorder._flush_pending_click_events(time.monotonic() + 1.0)
                steps = recorder.snapshot_steps()
                self.assertEqual(len(steps), 1)
                self.assertEqual(humanize_step(steps[0]), "Нажал на «Регламент»")
            finally:
                recorder.close()

    def test_duplicate_helper_click_after_matched_touch_is_ignored(self) -> None:
        ui_xml = hierarchy_xml(
            '<node index="1" text="" resource-id="" class="android.view.ViewGroup" '
            'package="com.example.app" content-desc="Регламент" clickable="true" '
            'bounds="[10,300][500,400]" />'
        )
        click = UiEvent(
            event_type=TYPE_VIEW_CLICKED,
            package="com.example.app",
            class_name="android.view.ViewGroup",
            content_desc="Регламент",
            bounds=(10, 300, 500, 400),
            clickable=True,
            event_time=7000,
        )
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            recorder = Recorder(
                FakeAdb(lines=[]),
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
            )
            try:
                recorder._helper_active = True
                recorder._store_snapshot(UiSnapshot.from_xml(ui_xml))
                recorder._append_gesture(
                    Gesture("tap", "Тап: (100, 350)", start=(100, 350))
                )
                recorder._handle_click_event(
                    click, time.monotonic(), from_helper=True
                )
                recorder._handle_click_event(
                    click, time.monotonic(), from_helper=True
                )
                recorder._flush_pending_click_events(time.monotonic() + 1.0)
                steps = recorder.snapshot_steps()
                self.assertEqual(len(steps), 1)
                self.assertEqual(humanize_step(steps[0]), "Нажал на «Регламент»")
            finally:
                recorder.close()

    def test_nested_list_item_click_matches_touch_outside_child_bounds(self) -> None:
        ui_xml = hierarchy_xml(
            '<node index="1" text="" resource-id="" class="android.view.ViewGroup" '
            'package="com.example.app" content-desc="Регламент" clickable="true" '
            'bounds="[10,300][500,400]" />'
        )
        child_click = UiEvent(
            event_type=TYPE_VIEW_CLICKED,
            package="com.example.app",
            class_name="android.view.ViewGroup",
            content_desc="Регламент",
            bounds=(100, 310, 400, 390),
            clickable=True,
            event_time=7000,
        )
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            recorder = Recorder(
                FakeAdb(lines=[]),
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
            )
            try:
                recorder._helper_active = True
                recorder._store_snapshot(UiSnapshot.from_xml(ui_xml))
                recorder._append_gesture(
                    Gesture("tap", "Тап: (50, 350)", start=(50, 350))
                )
                recorder._handle_click_event(
                    child_click, time.monotonic(), from_helper=True
                )
                recorder._flush_pending_click_events(time.monotonic() + 1.0)
                steps = recorder.snapshot_steps()
                self.assertEqual(len(steps), 1)
                self.assertEqual(humanize_step(steps[0]), "Нажал на «Регламент»")
                self.assertEqual(
                    recorder.diagnostics["click_touch_geometry_mismatch"], 0
                )
            finally:
                recorder.close()

    def test_helper_click_matches_pending_touch_by_bounds(self) -> None:
        first_click = button_click("Первая", (100, 1000, 500, 1400))
        second_click = button_click("Вторая", (600, 1000, 1000, 1400))
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            recorder = Recorder(
                FakeAdb(lines=[]),
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
            )
            try:
                recorder._helper_active = True
                recorder._store_snapshot(UiSnapshot.from_xml(TWO_BUTTONS_XML))
                recorder._append_gesture(
                    Gesture("tap", "Тап: (300, 1200)", start=(300, 1200))
                )
                self.assertIn("Первая", recorder.snapshot_steps()[0].description)

                recorder._handle_click_event(
                    second_click, time.monotonic(), from_helper=True
                )
                steps = recorder.snapshot_steps()
                self.assertEqual(len(steps), 1)
                self.assertIn("Первая", steps[0].description)
                self.assertNotIn("Вторая", steps[0].description)
                with recorder._step_lock:
                    self.assertEqual(len(recorder._pending_touch_steps), 1)
                    self.assertEqual(len(recorder._pending_click_events), 1)
                self.assertEqual(
                    recorder.diagnostics["click_touch_geometry_mismatch"], 1
                )

                recorder._handle_click_event(
                    first_click, time.monotonic(), from_helper=True
                )
                steps = recorder.snapshot_steps()
                self.assertEqual(len(steps), 1)
                self.assertIn("Первая", steps[0].description)
                self.assertNotIn("Вторая", steps[0].description)
                with recorder._step_lock:
                    self.assertEqual(len(recorder._pending_touch_steps), 0)
                    self.assertEqual(len(recorder._pending_click_events), 1)
            finally:
                recorder.close()

    def test_touch_matches_pending_click_by_bounds(self) -> None:
        second_click = button_click("Вторая", (600, 1000, 1000, 1400))
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            recorder = Recorder(
                FakeAdb(lines=[]),
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
            )
            try:
                recorder._helper_active = True
                recorder._store_snapshot(UiSnapshot.from_xml(TWO_BUTTONS_XML))
                recorder._handle_click_event(
                    second_click, time.monotonic(), from_helper=True
                )
                with recorder._step_lock:
                    self.assertEqual(len(recorder._pending_click_events), 1)

                recorder._append_gesture(
                    Gesture("tap", "Тап: (300, 1200)", start=(300, 1200))
                )
                steps = recorder.snapshot_steps()
                self.assertEqual(len(steps), 1)
                self.assertIn("Первая", steps[0].description)
                self.assertNotIn("Вторая", steps[0].description)
                with recorder._step_lock:
                    self.assertEqual(len(recorder._pending_click_events), 1)
                self.assertEqual(
                    recorder.diagnostics["click_touch_geometry_mismatch"], 1
                )

                recorder._flush_pending_click_events(time.monotonic() + 1.0)
                steps = recorder.snapshot_steps()
                self.assertEqual([step.action for step in steps], ["tap", "tap"])
                self.assertIn("Вторая", steps[1].description)
            finally:
                recorder.close()

    def test_helper_text_input_is_merged(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = HelperUiFakeAdb(BUTTON_XML, lines=[])
            recorder = Recorder(
                adb,
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
            )
            try:
                recorder.start()
                adb.helper.on_event(
                    UiEvent(
                        event_type="TYPE_VIEW_FOCUSED",
                        package="com.example.app",
                        class_name="android.widget.EditText",
                        content_desc="Пароль",
                        resource_id="com.example.app:id/password_input",
                        bounds=(60, 1000, 1020, 1400),
                        editable=True,
                        focused=True,
                        is_password=True,
                    )
                )
                for text in ("2", "22"):
                    adb.helper.on_event(
                        UiEvent(
                            event_type="TYPE_VIEW_TEXT_CHANGED",
                            package="com.example.app",
                            class_name="android.widget.EditText",
                            text=text,
                            content_desc="Пароль",
                            resource_id="com.example.app:id/password_input",
                            bounds=(60, 1000, 1020, 1400),
                            editable=True,
                            is_password=True,
                        )
                    )
                self.assertTrue(
                    wait_until(
                        lambda: any(
                            step.action == "input" and step.input_text == "22"
                            for step in recorder.snapshot_steps()
                        )
                    )
                )
                inputs = [
                    step
                    for step in recorder.snapshot_steps()
                    if step.action == "input"
                ]
                self.assertEqual(len(inputs), 1)
                self.assertEqual(inputs[0].input_text, "22")
            finally:
                recorder.close()

    def test_helper_scroll_is_single_step_and_keeps_real_click(self) -> None:
        scroll_event = UiEvent(
            event_type=TYPE_VIEW_SCROLLED,
            package="com.example.app",
            class_name="androidx.recyclerview.widget.RecyclerView",
            content_desc="Elements List",
            resource_id="com.example.app:id/list",
            bounds=(0, 200, 500, 1200),
            scrollable=True,
            scroll_container="com.example.app:id/list",
        )
        click_event = UiEvent(
            event_type=TYPE_VIEW_CLICKED,
            package="com.example.app",
            class_name="android.view.ViewGroup",
            content_desc="Контроль",
            bounds=(10, 300, 240, 400),
            clickable=True,
            scroll_container="com.example.app:id/list",
        )
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = HelperUiFakeAdb(SCROLL_LIST_XML, lines=swipe_lines())
            recorder = Recorder(
                adb,
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
            )
            try:
                recorder.start()
                self.assertTrue(wait_until(lambda: recorder.step_count() == 1))
                adb.helper.on_event(click_event)
                adb.helper.on_event(scroll_event)
                time.sleep(0.2)
                adb.helper.on_event(scroll_event)
                adb.helper.on_event(click_event)
                self.assertTrue(wait_until(lambda: recorder.step_count() >= 2))
                steps = recorder.snapshot_steps()
                self.assertEqual(len(steps), 2)
                self.assertEqual(steps[0].action, "swipe")
                self.assertEqual(
                    humanize_step(steps[0]),
                    "Прокрутил список элементов",
                )
                self.assertEqual(steps[1].action, "tap")
                self.assertEqual(humanize_step(steps[1]), "Нажал на «Контроль»")
            finally:
                recorder.close()

    def test_screen_scroll_does_not_cancel_click_that_opened_it(self) -> None:
        click_event = UiEvent(
            event_type=TYPE_VIEW_CLICKED,
            package="com.example.app",
            class_name="android.view.ViewGroup",
            content_desc="Открыть список",
            bounds=(10, 300, 240, 400),
            clickable=True,
            scroll_container="com.example.app:id/old_list",
        )
        scroll_event = UiEvent(
            event_type=TYPE_VIEW_SCROLLED,
            package="com.example.app",
            class_name="androidx.recyclerview.widget.RecyclerView",
            resource_id="com.example.app:id/new_list",
            bounds=(0, 200, 500, 1200),
            scrollable=True,
            scroll_container="com.example.app:id/new_list",
        )
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = HelperUiFakeAdb(SCROLL_LIST_XML, lines=swipe_lines())
            recorder = Recorder(
                adb,
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
            )
            try:
                recorder.start()
                self.assertTrue(wait_until(lambda: recorder.step_count() == 1))
                adb.helper.on_event(click_event)
                adb.helper.on_event(scroll_event)
                self.assertTrue(
                    wait_until(
                        lambda: any(
                            step.action == "tap"
                            for step in recorder.snapshot_steps()
                        )
                    )
                )
                actions = [step.action for step in recorder.snapshot_steps()]
                self.assertIn("tap", actions)
                self.assertIn("swipe", actions)
            finally:
                recorder.close()

    def test_scroll_steps_merge_across_non_action_steps(self) -> None:
        scroll_event = UiEvent(
            event_type=TYPE_VIEW_SCROLLED,
            package="com.example.app",
            class_name="androidx.recyclerview.widget.RecyclerView",
            resource_id="com.example.app:id/list",
            bounds=(0, 200, 500, 1200),
            scrollable=True,
            scroll_container="com.example.app:id/list",
        )
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = HelperUiFakeAdb(SCROLL_LIST_XML, lines=swipe_lines())
            recorder = Recorder(
                adb,
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
            )
            try:
                recorder.start()
                self.assertTrue(wait_until(lambda: recorder.step_count() == 1))
                with recorder._step_lock:
                    recorder._steps.append(
                        Step(
                            action="ui_change",
                            description="Открылся экран «Список»",
                        )
                    )
                adb.helper.on_event(scroll_event)
                time.sleep(0.2)
                steps = recorder.snapshot_steps()
                self.assertEqual(
                    [step.action for step in steps],
                    ["swipe", "ui_change"],
                )
            finally:
                recorder.close()

    def test_drag_gesture_suppresses_helper_clicks(self) -> None:
        click_event = UiEvent(
            event_type=TYPE_VIEW_CLICKED,
            package="com.example.app",
            class_name="android.view.ViewGroup",
            content_desc="Перемещение",
            bounds=(10, 100, 240, 200),
            clickable=True,
            scroll_container="com.example.app:id/list",
        )
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = HelperLogcatUiFakeAdb(
                BUTTON_XML,
                [
                    motion_line("ACTION_DOWN", 100, 500),
                    motion_line("ACTION_MOVE", 100, 400),
                ],
                lines=[],
            )
            recorder = Recorder(
                adb,
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
            )
            try:
                recorder.start()
                self.assertTrue(
                    wait_until(lambda: recorder._is_touch_dragging(time.monotonic()))
                )
                adb.helper.on_event(click_event)
                self.assertTrue(
                    wait_until(
                        lambda: recorder.diagnostics[
                            "helper_clicks_suppressed_drag"
                        ]
                        == 1
                    )
                )
                self.assertEqual(recorder.snapshot_steps(), [])
            finally:
                recorder.close()

    def test_new_touch_after_drag_keeps_helper_click(self) -> None:
        click_event = UiEvent(
            event_type=TYPE_VIEW_CLICKED,
            package="com.example.app",
            class_name="android.view.ViewGroup",
            content_desc="Контроль",
            bounds=(10, 100, 240, 200),
            clickable=True,
            scroll_container="com.example.app:id/list",
        )
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = HelperLogcatUiFakeAdb(
                BUTTON_XML,
                [
                    motion_line("ACTION_DOWN", 100, 500),
                    motion_line("ACTION_MOVE", 100, 400),
                    motion_line("ACTION_UP", 100, 400),
                    motion_line("ACTION_DOWN", 100, 300),
                ],
                lines=[],
            )
            recorder = Recorder(
                adb,
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
            )
            try:
                recorder.start()
                self.assertTrue(
                    wait_until(
                        lambda: recorder._touch_active
                        and not recorder._is_touch_dragging(time.monotonic())
                    )
                )
                adb.helper.on_event(click_event)
                self.assertTrue(wait_until(lambda: recorder.step_count() == 1))
                self.assertEqual(recorder.snapshot_steps()[0].action, "tap")
            finally:
                recorder.close()

    def test_logcat_back_key_records_step_and_dedupes_getevent(self) -> None:
        scroll_event = UiEvent(
            event_type=TYPE_VIEW_SCROLLED,
            package="com.example.app",
            class_name="androidx.recyclerview.widget.RecyclerView",
            resource_id="com.example.app:id/list",
            bounds=(0, 200, 500, 1200),
            scrollable=True,
            scroll_container="com.example.app:id/list",
        )
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = HelperLogcatUiFakeAdb(
                BUTTON_XML,
                [key_line("ACTION_DOWN", "KEYCODE_BACK", 2390837)],
                lines=[ev("EV_KEY", "KEY_BACK", 1, 2390.837)],
            )
            recorder = Recorder(
                adb,
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
            )
            try:
                recorder.start()
                self.assertTrue(wait_until(lambda: recorder.step_count() == 1))
                time.sleep(0.3)
                steps = recorder.snapshot_steps()
                self.assertEqual(len(steps), 1)
                self.assertEqual(steps[0].action, "key")
                self.assertEqual(humanize_step(steps[0]), "Нажал кнопку «Назад»")
                adb.helper.on_event(scroll_event)
                time.sleep(0.2)
                self.assertEqual(recorder.step_count(), 1)
            finally:
                recorder.close()

    def test_helper_click_without_real_touch_is_suppressed(self) -> None:
        click_event = UiEvent(
            event_type=TYPE_VIEW_CLICKED,
            package="com.example.app",
            class_name="android.view.ViewGroup",
            content_desc="Фоторюкзак",
            bounds=(10, 100, 240, 200),
            clickable=True,
            event_time=9000,
        )
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = HelperLogcatUiFakeAdb(
                BUTTON_XML,
                [
                    motion_line("ACTION_DOWN", 100, 500, 1000),
                    motion_line("ACTION_UP", 100, 500, 1100),
                ],
                lines=[],
            )
            recorder = Recorder(
                adb,
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
            )
            try:
                recorder.start()
                self.assertTrue(
                    wait_until(
                        lambda: recorder._touch_log_seen
                        and not recorder._touch_active
                    )
                )
                adb.helper.on_event(click_event)
                self.assertTrue(
                    wait_until(
                        lambda: recorder.diagnostics[
                            "helper_clicks_without_touch"
                        ]
                        == 1
                    )
                )
                self.assertEqual(recorder.snapshot_steps(), [])
            finally:
                recorder.close()

    def test_helper_click_with_real_touch_is_recorded(self) -> None:
        click_event = UiEvent(
            event_type=TYPE_VIEW_CLICKED,
            package="com.example.app",
            class_name="android.view.ViewGroup",
            content_desc="Контроль",
            bounds=(10, 100, 240, 200),
            clickable=True,
            event_time=1100,
        )
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = HelperLogcatUiFakeAdb(
                BUTTON_XML,
                [
                    motion_line("ACTION_DOWN", 100, 500, 1000),
                    motion_line("ACTION_UP", 100, 500, 1100),
                ],
                lines=[],
            )
            recorder = Recorder(
                adb,
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
            )
            try:
                recorder.start()
                self.assertTrue(
                    wait_until(
                        lambda: recorder._touch_log_seen
                        and not recorder._touch_active
                    )
                )
                adb.helper.on_event(click_event)
                self.assertTrue(wait_until(lambda: recorder.step_count() == 1))
                self.assertEqual(recorder.snapshot_steps()[0].action, "tap")
            finally:
                recorder.close()

    def test_events_mode_records_dialog_result(self) -> None:
        dialog_event = (
            "12-15 13:52:25.500 EventType: TYPE_WINDOW_STATE_CHANGED; "
            "EventTime: 20; PackageName: com.example.app; "
            "[ ClassName: android.app.Dialog; Text: [Ошибка]; "
            "ContentDescription: null; IsEnabled: true; IsPassword: false; ]"
        )
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            recorder = Recorder(
                FakeAdb(lines=[]),
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
                ui_mode="events",
            )
            try:
                step = Step("tap", "Тап")
                recorder._steps.append(step)
                recorder._action_events.append((id(step), time.monotonic()))
                recorder._handle_ui_event_line(dialog_event)
                self.assertEqual(
                    recorder.snapshot_steps()[0].result,
                    "открылся диалог «Ошибка»",
                )
            finally:
                recorder.close()

    def test_events_mode_records_error_banner_result(self) -> None:
        banner_event = (
            "12-15 13:52:25.500 EventType: TYPE_WINDOW_CONTENT_CHANGED; "
            "EventTime: 21; PackageName: com.example.app; "
            "[ ClassName: android.widget.TextView; Text: [Неверный пароль]; "
            "ContentDescription: null; IsEnabled: true; IsPassword: false; ]"
        )
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            recorder = Recorder(
                FakeAdb(lines=[]),
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
                ui_mode="events",
            )
            try:
                step = Step("tap", "Тап")
                recorder._steps.append(step)
                recorder._action_events.append((id(step), time.monotonic()))
                recorder._handle_ui_event_line(banner_event)
                self.assertEqual(
                    recorder.snapshot_steps()[0].result,
                    "появилось сообщение «Неверный пароль»",
                )
            finally:
                recorder.close()

    def test_events_mode_waits_for_step_before_banner_result(self) -> None:
        banner_event = (
            "12-15 13:52:25.500 EventType: TYPE_ANNOUNCEMENT; "
            "EventTime: 22; PackageName: com.example.app; "
            "[ ClassName: android.widget.TextView; Text: [Неверный пароль]; "
            "ContentDescription: null; IsEnabled: true; IsPassword: false; ]"
        )
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            recorder = Recorder(
                FakeAdb(lines=[]),
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
                ui_mode="events",
            )
            try:
                recorder._handle_ui_event_line(banner_event)
                step = Step("tap", "Тап")
                recorder._apply_pending_event_result(step)
                self.assertEqual(step.result, "появилось сообщение «Неверный пароль»")
            finally:
                recorder.close()

    def test_repeated_key_without_ui_change_is_not_duplicated(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = UiFakeAdb(screen_xml("Вход"), lines=[])
            recorder = Recorder(
                adb,
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
                ui_poll_interval=0.02,
            )
            try:
                recorder.start()
                recorder._append_gesture(
                    Gesture(
                        "key",
                        "Нажата кнопка: Enter",
                        event_time=1.0,
                    )
                )
                recorder._append_gesture(
                    Gesture(
                        "key",
                        "Нажата кнопка: Enter",
                        event_time=1.5,
                    )
                )
                steps = recorder.snapshot_steps()
                self.assertEqual(len(steps), 2)
                self.assertEqual(
                    len([step for step in steps if not step.raw_only]), 1
                )
                self.assertTrue(steps[1].raw_only)
                self.assertEqual(recorder.diagnostics["duplicate_key_steps"], 1)
                adb.ui_xml = screen_xml("Главная")
                self.assertTrue(
                    wait_until(
                        lambda: any(
                            not step.raw_only
                            and "открылся экран «Главная»"
                            in step.result
                            for step in recorder.snapshot_steps()
                        )
                    )
                )
            finally:
                recorder.close()

    def test_standalone_screen_transition_is_raw_only(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = UiFakeAdb(screen_xml("Вход"), lines=[])
            recorder = Recorder(
                adb,
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
                ui_poll_interval=0.02,
            )
            try:
                recorder.start()
                adb.ui_xml = screen_xml("Главная")
                self.assertTrue(
                    wait_until(
                        lambda: any(
                            step.action == "ui_change"
                            and step.description.startswith("Открылся экран")
                            for step in recorder.snapshot_steps()
                        )
                    )
                )
                transitions = [
                    step
                    for step in recorder.snapshot_steps()
                    if step.action == "ui_change"
                    and step.description.startswith("Открылся экран")
                ]
                self.assertTrue(transitions)
                self.assertTrue(all(step.raw_only for step in transitions))
            finally:
                recorder.close()

    def test_error_message_is_appended_to_existing_step_result(self) -> None:
        error_xml = hierarchy_xml(
            '<node text="Не удалось выполнить задачу" resource-id="" '
            'class="android.widget.TextView" package="com.example.app" '
            'bounds="[60,1800][1020,1900]" />'
        )
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = UiFakeAdb(screen_xml("Вход"), lines=[])
            recorder = Recorder(
                adb,
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
                ui_poll_interval=0.02,
            )
            try:
                recorder.start()
                step = Step(
                    "tap",
                    "Тап",
                    result="открылся фрагмент «ReceiptRecountSkuFragment»",
                )
                with recorder._step_lock:
                    recorder._steps.append(step)
                    recorder._action_events.append(
                        (id(step), time.monotonic())
                    )
                adb.ui_xml = error_xml
                self.assertTrue(
                    wait_until(
                        lambda: "Не удалось выполнить задачу"
                        in recorder.snapshot_steps()[0].result
                    )
                )
                result = recorder.snapshot_steps()[0].result
                self.assertIn(
                    "открылся фрагмент «ReceiptRecountSkuFragment»", result
                )
                self.assertIn(
                    "появилось сообщение «Не удалось выполнить задачу»",
                    result,
                )
            finally:
                recorder.close()

    def test_stop_attaches_final_error_after_existing_result(self) -> None:
        error_xml = hierarchy_xml(
            '<node text="Не удалось выполнить задачу" resource-id="" '
            'class="android.widget.TextView" package="com.example.app" '
            'bounds="[60,1800][1020,1900]" />'
        )
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = UiFakeAdb(screen_xml("Вход"), lines=[])
            recorder = Recorder(
                adb,
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
                ui_poll_interval=5.0,
            )
            try:
                recorder.start()
                step = Step(
                    "tap",
                    "Тап",
                    result="открылся фрагмент «ReceiptRecountSkuFragment»",
                )
                with recorder._step_lock:
                    recorder._steps.append(step)
                    recorder._action_events.append(
                        (id(step), time.monotonic() - 5.0)
                    )
                adb.ui_xml = error_xml
                recorder.stop()
                steps = recorder.snapshot_steps()
                self.assertEqual(len(steps), 1)
                self.assertIn(
                    "появилось сообщение «Не удалось выполнить задачу»",
                    steps[0].result,
                )
            finally:
                recorder.close()

    def test_helper_scroll_without_real_touch_is_ignored(self) -> None:
        scroll_event = UiEvent(
            event_type=TYPE_VIEW_SCROLLED,
            package="com.example.app",
            class_name="androidx.recyclerview.widget.RecyclerView",
            resource_id="com.example.app:id/list",
            bounds=(0, 200, 500, 1200),
            scrollable=True,
            scroll_container="com.example.app:id/list",
        )
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = HelperUiFakeAdb(BUTTON_XML, lines=[])
            recorder = Recorder(
                adb,
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
            )
            try:
                recorder.start()
                adb.helper.on_event(scroll_event)
                self.assertTrue(
                    wait_until(
                        lambda: recorder.diagnostics["scroll_without_touch"]
                        == 1
                    )
                )
                self.assertEqual(recorder.snapshot_steps(), [])
            finally:
                recorder.close()

    def test_recorder_compacts_completed_scan_chain(self) -> None:
        shade = "Панель уведомлений Axelot Barcode Emulator Введите ШК"
        chain = [
            Step(
                "swipe",
                "Свайп: Status Bar Background",
                result=f"открылся экран «{shade}»",
                screen_title="0 /",
                fragment="StepSkuFragment",
            ),
            Step(
                "tap",
                "Тап: кнопка «Введите ШК»",
                element=UiElement(text="Введите ШК"),
                screen_title=shade,
            ),
            Step(
                "tap",
                "Тап: кнопка «Вставить»",
                element=UiElement(text="Вставить"),
                screen_title=shade,
            ),
            Step(
                "input",
                "Ввод текста в поле «Введите ШК»",
                element=UiElement(
                    hint="Введите ШК",
                    class_name="android.widget.EditText",
                    editable=True,
                ),
                input_text="0155522288855500217300019935001",
                screen_title=shade,
            ),
            Step(
                "tap",
                "Тап: кнопка «Отправить»",
                element=UiElement(text="Отправить"),
                screen_title=shade,
            ),
        ]
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            adb = FakeAdb(lines=[])
            recorder = Recorder(
                adb,
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
                ui_enabled=False,
            )
            try:
                recorder.start()
                with recorder._step_lock:
                    recorder._steps.extend(chain)
                    recorder._action_events.append(
                        (id(chain[-1]), time.monotonic())
                    )
                recorder._maybe_compact_scan_chain()
                steps = recorder.snapshot_steps()
                self.assertEqual(steps[-1].action, "scan")
                self.assertEqual(
                    humanize_step(steps[-1]),
                    "Отсканировать «0155522288855500217300019935001»",
                )
                self.assertEqual(
                    recorder.diagnostics["scan_chains_compacted"], 1
                )
                self.assertEqual(
                    [step.action for step in steps[:-1]],
                    ["swipe", "tap", "tap", "input", "tap"],
                )
            finally:
                recorder.close()

    def test_fragment_transition_updates_context_after_action(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ath_rec_") as tmp:
            recorder = Recorder(
                FakeAdb(),
                "emulator-5554",
                DISPLAY,
                TOUCH,
                screenshot_delay=0.01,
                temp_root=tmp,
                package="com.example.app",
                ui_mode="events",
            )
            try:
                step = Step("tap", "Тап")
                recorder._steps.append(step)
                recorder._action_events.append((id(step), time.monotonic()))
                event = parse_logcat_line(
                    "12-15 13:52:25.000 100 200 D FragmentManager: show NextFragment",
                    "com.example.app",
                )
                recorder._schedule_context_transition(event)
                self.assertEqual(
                    recorder.snapshot_steps()[0].result,
                    "открылся фрагмент «NextFragment»",
                )
                self.assertNotEqual(
                    recorder._tracker.context().fragment, "NextFragment"
                )
                self.assertTrue(
                    wait_until(
                        lambda: recorder._tracker.context().fragment
                        == "NextFragment"
                    )
                )
            finally:
                recorder.close()


if __name__ == "__main__":
    unittest.main()
