"""Тесты разбора иерархии UIAutomator и определения элементов."""

from __future__ import annotations

import unittest

from android_test_helper.ui_hierarchy import (
    UiSnapshot,
    detect_screen_title,
    describe_element,
    field_key,
    humanize_resource_name,
    input_description,
    parse_ui_bounds,
    parse_ui_elements,
)

HIERARCHY = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
<hierarchy rotation="0">
  <node index="0" text="" resource-id="" class="android.widget.FrameLayout" package="com.example.app" content-desc="" checkable="false" checked="false" clickable="false" enabled="true" focusable="false" focused="false" scrollable="false" long-clickable="false" password="false" selected="false" bounds="[0,0][1080,2400]">
    <node index="0" text="Вход в приложение" resource-id="com.example.app:id/title" class="android.widget.TextView" package="com.example.app" content-desc="" clickable="false" enabled="true" focusable="false" focused="false" scrollable="false" long-clickable="false" password="false" selected="false" bounds="[100,200][800,300]" />
    <node index="1" text="Войти" resource-id="com.example.app:id/login_button" class="android.widget.Button" package="com.example.app" content-desc="" clickable="true" enabled="true" focusable="true" focused="false" scrollable="false" long-clickable="false" password="false" selected="false" bounds="[100,1000][980,1400]" />
    <node index="2" text="user@example.com" resource-id="com.example.app:id/email" class="android.widget.EditText" package="com.example.app" content-desc="" clickable="true" enabled="true" focusable="true" focused="true" scrollable="false" long-clickable="true" password="false" selected="false" bounds="[60,500][1020,700]" />
    <node index="3" text="" resource-id="com.example.app:id/list" class="androidx.recyclerview.widget.RecyclerView" package="com.example.app" content-desc="" clickable="false" enabled="true" focusable="false" focused="false" scrollable="true" long-clickable="false" password="false" selected="false" bounds="[0,1500][1080,2350]" />
  </node>
</hierarchy>
"""


class BoundsTests(unittest.TestCase):
    def test_parse_bounds(self) -> None:
        self.assertEqual(parse_ui_bounds("[10,20][30,40]"), (10, 20, 30, 40))

    def test_invalid_bounds(self) -> None:
        self.assertIsNone(parse_ui_bounds(""))
        self.assertIsNone(parse_ui_bounds("[10,20][5,40]"))


class HumanizeResourceTests(unittest.TestCase):
    def test_humanize_common_field_ids(self) -> None:
        self.assertEqual(humanize_resource_name("com.app:id/et_email"), "Email")
        self.assertEqual(humanize_resource_name("login_button"), "Логин")
        self.assertEqual(humanize_resource_name("password"), "Пароль")
        self.assertEqual(humanize_resource_name("et_phone_number"), "Телефон Номер")
        self.assertEqual(humanize_resource_name(""), "")

    def test_detect_screen_title(self) -> None:
        snapshot = UiSnapshot.from_xml(
            '<hierarchy><node text="" class="android.widget.FrameLayout" '
            'package="com.example.app" bounds="[0,0][1080,2400]">'
            '<node text="Вход в приложение" resource-id="com.example.app:id/toolbar_title" '
            'class="android.widget.TextView" package="com.example.app" '
            'bounds="[40,100][900,180]" />'
            '<node text="Войти" resource-id="com.example.app:id/login_button" '
            'class="android.widget.Button" package="com.example.app" clickable="true" '
            'bounds="[100,1000][980,1400]" />'
            '</node></hierarchy>'
        )
        self.assertEqual(
            detect_screen_title(snapshot, package="com.example.app"),
            "Вход в приложение",
        )

    def test_input_description_uses_hint_and_field_mode(self) -> None:
        snapshot = UiSnapshot.from_xml(
            '<hierarchy><node text="" resource-id="" class="android.widget.EditText" '
            'package="com.example.app" hint="Введите пароль" password="true" '
            'focused="true" bounds="[0,0][500,120]" /></hierarchy>'
        )
        element = snapshot.editable_elements()[0]
        self.assertEqual(element.input_mode, "пароль")
        self.assertEqual(
            input_description(element, "22"),
            "Ввод текста в поле «Введите пароль» (режим: пароль): «22»",
        )

    def test_input_mode_detection(self) -> None:
        base = (
            '<hierarchy><node text="" resource-id="{rid}" '
            'class="android.widget.EditText" package="com.example.app" '
            'hint="{hint}" bounds="[0,0][500,120]" /></hierarchy>'
        )
        email = UiSnapshot.from_xml(
            base.format(rid="com.example.app:id/et_email", hint="")
        ).editable_elements()[0]
        phone = UiSnapshot.from_xml(
            base.format(rid="", hint="Введите телефон")
        ).editable_elements()[0]
        code = UiSnapshot.from_xml(
            base.format(rid="", hint="Код из SMS")
        ).editable_elements()[0]
        self.assertEqual(email.input_mode, "email")
        self.assertEqual(phone.input_mode, "телефон")
        self.assertEqual(code.input_mode, "число")

    def test_field_key_distinguishes_same_id_with_different_hint(self) -> None:
        base = (
            '<hierarchy><node text="" resource-id="com.example.app:id/et_qty" '
            'class="android.widget.EditText" package="com.example.app" '
            'hint="{hint}" bounds="[0,0][500,120]" /></hierarchy>'
        )
        first = UiSnapshot.from_xml(
            base.format(hint="Количество по документу")
        ).editable_elements()[0]
        second = UiSnapshot.from_xml(
            base.format(hint="Количество по факту")
        ).editable_elements()[0]
        self.assertNotEqual(field_key(first), field_key(second))

    def test_field_mode_uses_button_bottom_panel_state(self) -> None:
        def snapshot(button_text: str) -> UiSnapshot:
            return UiSnapshot.from_xml(
                '<hierarchy><node text="" class="android.widget.FrameLayout" '
                'package="com.example.app" bounds="[0,0][1080,2400]">'
                '<node text="" resource-id="com.example.app:id/editTextBottomPanel" '
                'class="android.widget.EditText" package="com.example.app" '
                'hint="Поле ввода" bounds="[20,1000][800,1100]" />'
                f'<node text="{button_text}" '
                'resource-id="com.example.app:id/buttonBottomPanel" '
                'class="android.widget.Button" package="com.example.app" '
                'clickable="true" bounds="[820,1000][1060,1100]" />'
                "</node></hierarchy>"
            )

        select_list = snapshot("SelectList").editable_elements()[0]
        self.assertEqual(select_list.mode_text, "SelectList")
        self.assertEqual(select_list.field_mode, "список")
        self.assertEqual(
            input_description(select_list, "EU"),
            "Ввод текста в поле «Поле ввода» (режим: список) "
            "(resource-id: com.example.app:id/editTextBottomPanel): «EU»",
        )
        self.assertEqual(snapshot("Input").editable_elements()[0].field_mode, "ввод")
        self.assertEqual(snapshot("Something").editable_elements()[0].field_mode, "другое")


class ParseHierarchyTests(unittest.TestCase):
    def test_parse_elements(self) -> None:
        elements = parse_ui_elements(HIERARCHY)
        self.assertEqual(len(elements), 5)
        button = next(element for element in elements if element.resource_short == "login_button")
        self.assertEqual(button.label, "Войти")
        self.assertEqual(button.bounds, (100, 1000, 980, 1400))
        self.assertTrue(button.clickable)
        self.assertEqual(button.short_class, "Button")

    def test_parse_with_service_prefix(self) -> None:
        xml = "UI hierchary dumped to: /sdcard/window_dump.xml\n" + HIERARCHY
        self.assertEqual(len(parse_ui_elements(xml)), 5)

    def test_parse_garbage_returns_empty(self) -> None:
        self.assertEqual(parse_ui_elements(""), [])
        self.assertEqual(parse_ui_elements("not xml at all"), [])

    def test_regex_fallback_for_malformed_xml(self) -> None:
        broken = '<hierarchy><node text="OK" class="android.widget.Button" clickable="true" bounds="[0,0][100,100]"</hierarchy>'
        elements = parse_ui_elements(broken)
        self.assertEqual(len(elements), 1)
        self.assertEqual(elements[0].text, "OK")

    def test_entities_are_decoded_once(self) -> None:
        xml = (
            '<hierarchy><node text="A &amp; B" class="android.widget.TextView" '
            'bounds="[0,0][100,100]" /></hierarchy>'
        )
        elements = parse_ui_elements(xml)
        self.assertEqual(elements[0].text, "A & B")


class SnapshotTests(unittest.TestCase):
    def setUp(self) -> None:
        self.snapshot = UiSnapshot.from_xml(HIERARCHY)

    def test_find_clickable_button_at_point(self) -> None:
        element = self.snapshot.find_at(540, 1200)
        assert element is not None
        self.assertEqual(element.resource_short, "login_button")
        self.assertEqual(describe_element(element), "кнопка «Войти» (resource-id: com.example.app:id/login_button)")

    def test_find_text_at_point(self) -> None:
        element = self.snapshot.find_at(200, 250)
        assert element is not None
        self.assertEqual(element.resource_short, "title")
        self.assertIn("Вход в приложение", describe_element(element))

    def test_find_none_outside_elements(self) -> None:
        self.assertIsNone(self.snapshot.find_at(540, 850))

    def test_focused_editable(self) -> None:
        element = self.snapshot.focused_editable()
        assert element is not None
        self.assertEqual(element.resource_short, "email")
        self.assertTrue(element.is_editable)
        self.assertIn("Ввод текста в поле «Email»", input_description(element, "abc"))
        self.assertIn("«abc»", input_description(element, "abc"))

    def test_scrollable_container(self) -> None:
        element = self.snapshot.find_scrollable_containing(500, 1600, 500, 2200)
        assert element is not None
        self.assertEqual(element.resource_short, "list")
        self.assertIn("список", describe_element(element))

    def test_describe_without_label_uses_resource_id(self) -> None:
        element = UiSnapshot.from_xml(
            '<hierarchy><node text="" resource-id="com.example.app:id/icon" '
            'class="android.widget.ImageButton" package="com.example.app" '
            'bounds="[0,0][50,50]" /></hierarchy>'
        ).find_at(10, 10)
        assert element is not None
        self.assertEqual(describe_element(element), "кнопка (resource-id: com.example.app:id/icon)")

    def test_input_description_shows_password_value(self) -> None:
        element = UiSnapshot.from_xml(
            '<hierarchy><node text="" resource-id="com.example.app:id/password" '
            'class="android.widget.EditText" package="com.example.app" '
            'password="true" bounds="[0,0][100,100]" /></hierarchy>'
        ).editable_elements()[0]
        description = input_description(element, "secret")
        self.assertIn("secret", description)
        self.assertNotIn("•", description)


if __name__ == "__main__":
    unittest.main()
