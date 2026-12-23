"""Тесты контекста экрана и разбора logcat."""

from __future__ import annotations

import unittest

from android_test_helper.models import Step
from android_test_helper.screen_context import (
    ScreenContext,
    ScreenTracker,
    activity_short,
    describe_ui_change,
    describe_ui_changes,
    detect_form_change,
    detect_new_dialog,
    detect_new_elements,
    detect_new_message,
    format_context,
    fragment_short,
    merge_result_text,
    parse_activity_from_dumpsys,
    parse_key_event,
    parse_logcat_line,
    parse_touch_motion,
    step_group_label,
)
from android_test_helper.ui_hierarchy import UiSnapshot


def hierarchy(inner: str) -> str:
    return (
        '<hierarchy rotation="0"><node text="" class="android.widget.FrameLayout" '
        'package="com.example.app" bounds="[0,0][1080,2400]">'
        f"{inner}</node></hierarchy>"
    )


TITLE_XML = hierarchy(
    '<node text="Вход" resource-id="com.example.app:id/title" '
    'class="android.widget.TextView" package="com.example.app" '
    'bounds="[40,100][900,180]" />'
)


class LogcatParsingTests(unittest.TestCase):
    def test_activity_from_displayed(self) -> None:
        event = parse_logcat_line(
            "12-15 11:00:00.000  100  200 I ActivityTaskManager: "
            "Displayed com.example.app/.MainActivity: +123ms",
            "com.example.app",
        )
        self.assertEqual(event.activity, "com.example.app/.MainActivity")
        self.assertEqual(activity_short(event.activity), "MainActivity")

    def test_activity_from_start(self) -> None:
        event = parse_logcat_line(
            "12-15 11:00:00.000  100  200 I ActivityTaskManager: "
            "START u0 {act=android.intent.action.MAIN cmp=com.example.app/.LoginActivity} "
            "from uid 10123",
            "com.example.app",
        )
        self.assertEqual(event.activity, "com.example.app/.LoginActivity")

    def test_fragment_from_log_line(self) -> None:
        event = parse_logcat_line(
            "12-15 11:00:00.000  100  200 D FragmentManager: "
            "Replaced fragment com.example.app.ui.LoginFragment{abc}",
            "com.example.app",
        )
        self.assertEqual(event.fragment, "LoginFragment")
        self.assertEqual(fragment_short("com.example.app.ui.LoginFragment"), "LoginFragment")

    def test_error_event(self) -> None:
        event = parse_logcat_line(
            "12-15 11:00:00.000  100  200 E MyApp: Неверный пароль",
            "com.example.app",
        )
        self.assertEqual(event.error, "MyApp: Неверный пароль")

    def test_noisy_error_is_ignored(self) -> None:
        event = parse_logcat_line(
            "12-15 11:00:00.000  100  200 E OpenGLRenderer: Failed to create context",
            "com.example.app",
        )
        self.assertEqual(event.error, "")

    def test_plain_line_without_threadtime(self) -> None:
        event = parse_logcat_line("E/MyApp: Ошибка")
        self.assertEqual(event.level, "E")
        self.assertEqual(event.tag, "MyApp")
        self.assertEqual(event.message, "Ошибка")
        self.assertEqual(event.error, "MyApp: Ошибка")

    def test_parse_activity_from_dumpsys(self) -> None:
        output = """
ResumedActivity: ActivityRecord{123 u0 com.example.app/.MainActivity t45}
"""
        self.assertEqual(
            parse_activity_from_dumpsys(output, "com.example.app"),
            "com.example.app/.MainActivity",
        )

    def test_parse_activity_from_dumpsys_prefers_resumed(self) -> None:
        output = """
  mFocusedApp=ActivityRecord{1 u0 com.other.app/.OtherActivity t1}
  mResumedActivity: ActivityRecord{2 u0 com.example.app/.LoginActivity t2}
"""
        self.assertEqual(
            parse_activity_from_dumpsys(output, "com.example.app"),
            "com.example.app/.LoginActivity",
        )


class TrackerTests(unittest.TestCase):
    def test_tracker_combines_ui_activity_and_fragment(self) -> None:
        tracker = ScreenTracker("com.example.app")
        tracker.update_from_ui(UiSnapshot.from_xml(TITLE_XML))
        tracker.set_activity("com.example.app/.LoginActivity")
        tracker.apply_event(parse_logcat_line(
            "12-15 11:00:00.000 100 200 D FragmentManager: show LoginFragment",
            "com.example.app",
        ))
        context = tracker.context()
        self.assertEqual(context.title, "Вход")
        self.assertEqual(context.activity, "com.example.app/.LoginActivity")
        self.assertEqual(context.fragment, "LoginFragment")
        self.assertIn("Экран «Вход»", context.label)
        self.assertIn("Фрагмент «LoginFragment»", context.label)

    def test_activity_change_clears_fragment(self) -> None:
        tracker = ScreenTracker("com.example.app")
        tracker.set_activity("com.example.app/.LoginActivity")
        tracker.apply_event(parse_logcat_line(
            "12-15 11:00:00.000 100 200 D FragmentManager: show LoginFragment"
        ))
        tracker.set_activity("com.example.app/.MainActivity")
        self.assertEqual(tracker.context().fragment, "")

    def test_group_label(self) -> None:
        step = Step(
            "tap",
            "Тап",
            screen_title="Вход",
            activity="com.example.app/.LoginActivity",
            fragment="LoginFragment",
        )
        self.assertEqual(
            step_group_label(step),
            "Экран «Вход» • Фрагмент «LoginFragment»",
        )
        self.assertEqual(
            format_context("", "com.example.app/.LoginActivity", ""),
            "Экран «LoginActivity»",
        )


class ChangeDetectionTests(unittest.TestCase):
    def test_ui_title_change(self) -> None:
        pre = UiSnapshot.from_xml(TITLE_XML)
        post = UiSnapshot.from_xml(hierarchy(
            '<node text="Главная" resource-id="com.example.app:id/title" '
            'class="android.widget.TextView" package="com.example.app" '
            'bounds="[40,100][900,180]" />'
        ))
        result = describe_ui_change(
            pre,
            post,
            ScreenContext(title="Вход"),
            ScreenContext(title="Главная"),
        )
        self.assertEqual(result, "открылся экран «Главная»")

    def test_new_dialog_message(self) -> None:
        pre = UiSnapshot.from_xml(TITLE_XML)
        post_snapshot = UiSnapshot.from_xml(hierarchy(
            '<node text="Неверный пароль" '
            'resource-id="android:id/message" class="android.widget.TextView" '
            'package="com.example.app" bounds="[100,1000][900,1100]" />'
        ))
        self.assertEqual(
            detect_new_message(pre, post_snapshot), "Неверный пароль"
        )
        result = describe_ui_change(
            pre,
            post_snapshot,
            ScreenContext(title="Вход"),
            ScreenContext(title="Вход"),
        )
        self.assertEqual(result, "появилось сообщение «Неверный пароль»")

    def test_new_error_banner_without_resource_id(self) -> None:
        pre = UiSnapshot.from_xml(TITLE_XML)
        post_snapshot = UiSnapshot.from_xml(hierarchy(
            '<node text="Неверный пароль" resource-id="" '
            'class="android.widget.TextView" package="com.example.app" '
            'bounds="[60,1800][1020,1900]" />'
        ))
        self.assertEqual(
            detect_new_message(pre, post_snapshot), "Неверный пароль"
        )

    def test_new_element_is_described(self) -> None:
        pre = UiSnapshot.from_xml(TITLE_XML)
        post_snapshot = UiSnapshot.from_xml(hierarchy(
            '<node text="Промокод" resource-id="" '
            'class="android.widget.TextView" package="com.example.app" '
            'bounds="[60,600][1020,700]" />'
        ))
        self.assertEqual(detect_new_elements(pre, post_snapshot), ["Промокод"])
        self.assertEqual(
            describe_ui_change(
                pre,
                post_snapshot,
                ScreenContext(title="Вход"),
                ScreenContext(title="Вход"),
            ),
            "",
        )

    def test_new_dialog_is_described(self) -> None:
        pre = UiSnapshot.from_xml(TITLE_XML)
        post_snapshot = UiSnapshot.from_xml(hierarchy(
            '<node text="Ошибка" resource-id="android:id/alertTitle" '
            'class="android.widget.TextView" package="com.example.app" '
            'bounds="[100,800][900,900]" />'
            '<node text="Неверный пароль" resource-id="android:id/message" '
            'class="android.widget.TextView" package="com.example.app" '
            'bounds="[100,900][900,1000]" />'
        ))
        self.assertEqual(detect_new_dialog(pre, post_snapshot), "Ошибка")
        self.assertEqual(
            describe_ui_change(
                pre,
                post_snapshot,
                ScreenContext(title="Вход"),
                ScreenContext(title="Ошибка"),
            ),
            "открылся диалог «Ошибка»",
        )

    def test_dialog_on_form_with_field_is_described(self) -> None:
        pre = UiSnapshot.from_xml(hierarchy(
            '<node text="Email" resource-id="com.example.app:id/email" '
            'class="android.widget.EditText" package="com.example.app" '
            'bounds="[60,400][1020,500]" />'
        ))
        post = UiSnapshot.from_xml(hierarchy(
            '<node text="Email" resource-id="com.example.app:id/email" '
            'class="android.widget.EditText" package="com.example.app" '
            'bounds="[60,400][1020,500]" />'
            '<node text="Ошибка" resource-id="android:id/alertTitle" '
            'class="android.widget.TextView" package="com.example.app" '
            'bounds="[100,800][900,900]" />'
            '<node text="Неверный пароль" resource-id="android:id/message" '
            'class="android.widget.TextView" package="com.example.app" '
            'bounds="[100,900][900,1000]" />'
            '<node text="Повторите ввод" resource-id="com.example.app:id/retry" '
            'class="android.widget.EditText" package="com.example.app" '
            'bounds="[100,1000][900,1100]" />'
            '<node text="ОК" resource-id="android:id/button1" '
            'class="android.widget.Button" package="com.example.app" '
            'clickable="true" bounds="[700,1200][900,1300]" />'
        ))
        self.assertEqual(
            describe_ui_change(
                pre,
                post,
                ScreenContext(title="Форма"),
                ScreenContext(title="Ошибка"),
            ),
            "открылся диалог «Ошибка»",
        )

    def test_form_mode_and_hint_change(self) -> None:
        def form_xml(button_text: str, hint: str) -> str:
            return hierarchy(
                '<node text="" resource-id="com.example.app:id/editTextBottomPanel" '
                'class="android.widget.EditText" package="com.example.app" '
                f'hint="{hint}" bounds="[20,1000][800,1100]" />'
                f'<node text="{button_text}" '
                'resource-id="com.example.app:id/buttonBottomPanel" '
                'class="android.widget.Button" package="com.example.app" '
                'bounds="[820,1000][1060,1100]" />'
            )

        pre = UiSnapshot.from_xml(form_xml("SelectList", "Выберите партию"))
        post = UiSnapshot.from_xml(form_xml("Input", "Введите кол-во"))
        change = detect_form_change(pre, post)
        self.assertEqual(
            change,
            "у поля «Введите кол-во»: режим «список» → «ввод»",
        )
        result = describe_ui_change(
            pre,
            post,
            ScreenContext(title="Экран"),
            ScreenContext(title="Экран"),
        )
        self.assertEqual(result, change)

        same_mode = UiSnapshot.from_xml(form_xml("Input", "Введите кол-во"))
        changed_hint = UiSnapshot.from_xml(form_xml("Input", "Введите объект хранения"))
        self.assertEqual(
            detect_form_change(same_mode, changed_hint),
            "у поля «Введите объект хранения»: подсказка "
            "«Введите кол-во» → «Введите объект хранения»",
        )

    def test_form_field_added_is_described(self) -> None:
        pre = UiSnapshot.from_xml(hierarchy(
            '<node text="Email" resource-id="com.example.app:id/email" '
            'class="android.widget.EditText" package="com.example.app" '
            'bounds="[60,400][1020,500]" />'
        ))
        post = UiSnapshot.from_xml(hierarchy(
            '<node text="Email" resource-id="com.example.app:id/email" '
            'class="android.widget.EditText" package="com.example.app" '
            'bounds="[60,400][1020,500]" />'
            '<node text="" hint="Код из SMS" resource-id="com.example.app:id/sms_code" '
            'class="android.widget.EditText" package="com.example.app" '
            'bounds="[60,600][1020,700]" />'
        ))
        self.assertEqual(
            detect_form_change(pre, post), "появилось поле «Код из SMS»"
        )

    def test_fragment_and_error_message_are_listed_together(self) -> None:
        pre = UiSnapshot.from_xml(TITLE_XML)
        post = UiSnapshot.from_xml(hierarchy(
            '<node text="Не удалось выполнить задачу" resource-id="" '
            'class="android.widget.TextView" package="com.example.app" '
            'bounds="[60,1800][1020,1900]" />'
        ))
        changes = describe_ui_changes(
            pre,
            post,
            ScreenContext(title="Вход", fragment="OldFragment"),
            ScreenContext(
                title="Вход",
                fragment="ReceiptRecountSkuFragment",
            ),
        )
        self.assertIn(
            "открылся фрагмент «ReceiptRecountSkuFragment»", changes
        )
        self.assertIn(
            "появилось сообщение «Не удалось выполнить задачу»", changes
        )

    def test_merge_result_text_does_not_repeat_details(self) -> None:
        merged = merge_result_text(
            "открылся фрагмент «ReceiptRecountSkuFragment»",
            "появилось сообщение «Не удалось выполнить задачу»",
        )
        self.assertEqual(
            merged,
            "открылся фрагмент «ReceiptRecountSkuFragment»; "
            "появилось сообщение «Не удалось выполнить задачу»",
        )
        self.assertEqual(
            merge_result_text(merged, "появилось сообщение «Не удалось выполнить задачу»"),
            merged,
        )

    def test_touch_motion_is_parsed_from_logcat(self) -> None:
        touch = parse_touch_motion(
            "12-18 13:50:49.475  6918  6918 I LoadTaskActivity: "
            "Событие касания экрана MotionEvent { action=ACTION_MOVE, "
            "actionButton=0, id[0]=0, x[0]=245.25, y[0]=321.16, "
            "toolType[0]=TOOL_TYPE_FINGER, pointerCount=1, eventTime=625244 }"
        )
        self.assertIsNotNone(touch)
        assert touch is not None
        self.assertEqual(touch.action, "ACTION_MOVE")
        self.assertAlmostEqual(touch.x, 245.25)
        self.assertAlmostEqual(touch.y, 321.16)
        self.assertEqual(touch.event_time, 625244)
        self.assertIsNone(parse_touch_motion("обычная строка лога"))

    def test_key_event_is_parsed_from_logcat(self) -> None:
        key = parse_key_event(
            "12-18 14:20:15.062  6918  6918 I LoadTaskActivity: "
            "Событие физической кнопки KeyEvent { action=ACTION_DOWN, "
            "keyCode=KEYCODE_BACK, scanCode=158, metaState=0, flags=0x8, "
            "repeatCount=0, eventTime=2390837, downTime=2390837, "
            "deviceId=0, source=0x101 }"
        )
        self.assertIsNotNone(key)
        assert key is not None
        self.assertEqual(key.action, "ACTION_DOWN")
        self.assertEqual(key.key_code, "KEYCODE_BACK")
        self.assertEqual(key.event_time, 2390837)


if __name__ == "__main__":
    unittest.main()
