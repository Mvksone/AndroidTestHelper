"""Тесты формирования Markdown/HTML/ZIP баг-репорта."""

from __future__ import annotations

import base64
import tempfile
import unittest
import zipfile
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path

from android_test_helper.models import ReportMeta, Step, UiElement
from android_test_helper.report import (
    ReportScreenshot,
    build_clipboard_html,
    build_html,
    build_markdown,
    build_rtf,
    build_text,
    collect_report_screenshots,
    create_export_directory,
    export_report,
    humanize_step,
    humanize_step_base,
    image_data_uri,
    report_rows,
)

PNG = b"\x89PNG\r\n\x1a\n" + b"fake-png-payload"
MOMENT = datetime(2026, 12, 14, 16, 50, 23, tzinfo=timezone(timedelta(hours=3)))


class _HtmlImageCollector(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.images: list[dict[str, str]] = []

    def handle_starttag(self, tag, attrs) -> None:
        if tag == "img":
            self.images.append(dict(attrs))


def make_meta(**overrides) -> ReportMeta:
    values = dict(
        title='Не сохраняется <script>alert(1)</script> "вход"',
        description="Шаги:\n1. Открыть приложение\n2. Нажать «Войти»",
        expected_result="Открывается главный экран",
        actual_result="Показана ошибка «Нет связи»",
        generated_at=MOMENT,
        android_version="15",
        api_level="35",
        device_model="Pixel 7",
        device_serial="emulator-5554",
        package_name="com.example.app",
        app_version_name="1.2.3",
        app_version_code="45",
        branch="feature/login",
        commit="abcdef1234567890abcdef1234567890abcdef12",
        commit_short="abcdef1",
        repo_path="C:/work/example-app",
        working_tree_dirty=True,
        platform_version="8.3.27.1859",
        configuration="Управление торговлей 11.5",
        ib_type="Клиент-серверная",
        login_password="admin/admin",
        dt_path="C:/DT",
    )
    values.update(overrides)
    return ReportMeta(**values)


class ReportRowsTests(unittest.TestCase):
    def test_required_header_fields_present(self) -> None:
        rows = dict(report_rows(make_meta()))
        self.assertEqual(rows["Версия Android"], "15 (API 35)")
        self.assertEqual(rows["Версия приложения"], "1.2.3 (versionCode 45)")
        self.assertEqual(rows["Ветка"], "feature/login")
        self.assertEqual(rows["Коммит"], "abcdef1 (abcdef1234567890abcdef1234567890abcdef12)")
        self.assertEqual(rows["Тестируемое приложение"], "com.example.app")
        self.assertEqual(rows["Устройство"], "Pixel 7 (emulator-5554)")
        self.assertEqual(rows["Версия платформы"], "8.3.27.1859")
        self.assertEqual(rows["Конфигурация"], "Управление торговлей 11.5")
        self.assertEqual(rows["Тип ИБ"], "Клиент-серверная")
        self.assertEqual(rows["Лог/пар"], "admin/admin")
        self.assertEqual(rows["Путь к ДТ"], "C:/DT")
        self.assertNotIn("Git-репозиторий", rows)
        self.assertNotIn("Состояние рабочей копии", rows)
        self.assertNotIn("Дата формирования", rows)

    def test_unknown_values(self) -> None:
        rows = dict(
            report_rows(
                make_meta(
                    android_version="",
                    api_level="",
                    app_version_name="",
                    app_version_code="",
                    branch="",
                    commit="",
                    commit_short="",
                    working_tree_dirty=None,
                    platform_version="",
                    configuration="",
                    ib_type="",
                    login_password="",
                    dt_path="",
                )
            )
        )
        self.assertEqual(rows["Версия Android"], "не определён")
        self.assertEqual(rows["Версия приложения"], "не определён")
        self.assertEqual(rows["Ветка"], "не определён")
        self.assertEqual(rows["Коммит"], "не определён")
        self.assertEqual(rows["Версия платформы"], "—")
        self.assertEqual(rows["Конфигурация"], "—")
        self.assertEqual(rows["Тип ИБ"], "—")
        self.assertEqual(rows["Лог/пар"], "—")
        self.assertEqual(rows["Путь к ДТ"], "—")


class HumanizeTests(unittest.TestCase):
    def test_generic_container_uses_visible_label(self) -> None:
        element = UiElement(
            package="com.example.app",
            class_name="android.view.ViewGroup",
            content_desc="Контроль",
            bounds=(0, 0, 100, 100),
            clickable=True,
        )
        step = Step("tap", "Тап", element=element)
        self.assertEqual(humanize_step(step), "Нажал на «Контроль»")

    def test_technical_contract_label_is_humanized(self) -> None:
        button = UiElement(
            package="com.example.app",
            class_name="android.widget.Button",
            text="INPUT",
            bounds=(0, 0, 100, 100),
            clickable=True,
        )
        step = Step("tap", "Тап", element=button)
        self.assertEqual(humanize_step(step), "Нажал на кнопку «Ввод»")

    def test_password_field_uses_resource_name(self) -> None:
        field = UiElement(
            package="com.example.app",
            class_name="android.widget.EditText",
            resource_id="com.example.app:id/password_input",
            text="p",
            password=True,
            bounds=(0, 0, 100, 100),
            clickable=True,
        )
        step = Step("input", "Ввод", element=field, input_text="p")
        self.assertEqual(
            humanize_step(step),
            "В поле «Пароль» ввел значение «p»",
        )

    def test_unnamed_password_field_uses_mode(self) -> None:
        field = UiElement(
            package="com.example.app",
            text="p",
            password=True,
            editable=True,
            bounds=(0, 0, 100, 100),
        )
        step = Step("input", "Ввод", element=field, input_text="p")
        self.assertEqual(
            humanize_step(step),
            "В поле «Пароль» ввел значение «p»",
        )

    def test_custom_description_overrides_humanized_text(self) -> None:
        step = Step("tap", "Тап: кнопка «Войти»", custom_description="Нажал кнопку входа")
        self.assertEqual(humanize_step_base(step), "Нажал кнопку входа")
        self.assertEqual(humanize_step(step), "Нажал кнопку входа")
        step.result = "открылся экран «Главная»"
        self.assertEqual(
            humanize_step(step),
            "Нажал кнопку входа → открылся экран «Главная»",
        )


class RenderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.meta = make_meta()
        self.steps = [
            Step("tap", "Тап: (540, 1200)", MOMENT),
            Step("manual", 'Ручной шаг <b>с тегом</b> & "кавычками"', MOMENT),
        ]

    def test_markdown_contains_header_steps_and_images(self) -> None:
        md = build_markdown(
            self.meta,
            self.steps,
            {0: "screenshots/step-001.png", 1: "screenshots/step-002.png"},
        )
        self.assertIn("## Шапка баг-репорта", md)
        self.assertIn("| Версия Android | 15 (API 35) |", md)
        self.assertIn("| Версия приложения | 1.2.3 (versionCode 45) |", md)
        self.assertIn("| Ветка | feature/login |", md)
        self.assertIn(
            "| Коммит | abcdef1 (abcdef1234567890abcdef1234567890abcdef12) |", md
        )
        self.assertNotIn("Состояние рабочей копии", md)
        self.assertNotIn("Дата формирования", md)
        self.assertIn("## Шаги воспроизведения", md)
        self.assertIn("1. **16:50:23** — Тап: (540, 1200)", md)
        self.assertIn("![Шаг 1](screenshots/step-001.png)", md)
        self.assertIn("2. **16:50:23** — Ручной шаг <b>с тегом</b> & \"кавычками\"", md)

    def test_markdown_without_steps(self) -> None:
        md = build_markdown(self.meta, [])
        self.assertIn("_Шаги не записаны._", md)

    def test_text_report_contains_header_steps_and_images(self) -> None:
        text = build_text(
            self.meta,
            self.steps,
            {0: "screenshots/step-001.png"},
        )
        self.assertIn("Версия Android: 15 (API 35)", text)
        self.assertIn("Версия приложения: 1.2.3 (versionCode 45)", text)
        self.assertIn("Ветка: feature/login", text)
        self.assertIn("ШАГИ ВОСПРОИЗВЕДЕНИЯ", text)
        self.assertIn("1. [16:50:23] Тап: (540, 1200)", text)
        self.assertIn("Скриншот: screenshots/step-001.png", text)
        self.assertIn('2. [16:50:23] Ручной шаг <b>с тегом</b> & "кавычками"', text)
        self.assertNotIn("**", text)

    def test_text_report_without_steps(self) -> None:
        text = build_text(self.meta, [])
        self.assertIn("Шаги не записаны.", text)

    def test_steps_are_exported_as_user_actions(self) -> None:
        button = UiElement(
            package="com.example.app",
            class_name="android.widget.Button",
            text="Войти",
            resource_id="com.example.app:id/login_button",
            bounds=(0, 0, 100, 100),
            clickable=True,
        )
        login = UiElement(
            package="com.example.app",
            class_name="android.widget.EditText",
            content_desc="Логин",
            resource_id="com.example.app:id/login",
            bounds=(0, 100, 100, 200),
            clickable=True,
            focused=True,
        )
        password = UiElement(
            package="com.example.app",
            class_name="android.widget.EditText",
            content_desc="password",
            resource_id="com.example.app:id/password",
            bounds=(0, 200, 100, 300),
            clickable=True,
            focused=True,
            password=True,
        )
        steps = [
            Step("tap", "Тап:", MOMENT, element=button),
            Step("input", "Ввод:", MOMENT, element=login, input_text="11"),
            Step("input", "Ввод:", MOMENT, element=password, input_text="11"),
            Step("key", "Нажата кнопка: Назад", MOMENT),
        ]
        self.assertEqual(humanize_step(steps[0]), "Нажал на кнопку «Войти»")
        self.assertEqual(humanize_step(steps[1]), "В поле «Логин» ввел значение «11»")
        self.assertEqual(humanize_step(steps[2]), "В поле «Пароль» ввел значение «11»")
        self.assertEqual(humanize_step(steps[3]), "Нажал кнопку «Назад»")

        md = build_markdown(self.meta, steps)
        self.assertIn("1. **16:50:23** — Нажал на кнопку «Войти»", md)
        self.assertIn("2. **16:50:23** — В поле «Логин» ввел значение «11»", md)
        self.assertIn("3. **16:50:23** — В поле «Пароль» ввел значение «11»", md)
        self.assertIn("4. **16:50:23** — Нажал кнопку «Назад»", md)
        text = build_text(self.meta, steps)
        self.assertIn("2. [16:50:23] В поле «Логин» ввел значение «11»", text)
        html = build_html(self.meta, steps)
        self.assertIn("В поле «Пароль» ввел значение «11»", html)

    def test_user_steps_are_grouped_by_screen_and_raw_steps_are_hidden(self) -> None:
        button = UiElement(
            package="com.example.app",
            class_name="android.widget.Button",
            text="Войти",
            resource_id="com.example.app:id/login_button",
            bounds=(0, 0, 100, 100),
            clickable=True,
        )
        next_button = UiElement(
            package="com.example.app",
            class_name="android.widget.Button",
            text="Далее",
            resource_id="com.example.app:id/next_button",
            bounds=(0, 100, 100, 200),
            clickable=True,
        )
        steps = [
            Step("tap", "Тап: (540, 1200)", MOMENT, raw_only=True),
            Step(
                "tap",
                "Тап: кнопка «Войти»",
                MOMENT,
                element=button,
                screen_title="Вход",
                fragment="LoginFragment",
                result="открылся экран «Главная»",
            ),
            Step(
                "tap",
                "Тап: кнопка «Далее»",
                MOMENT,
                element=next_button,
                screen_title="Главная",
                activity="com.example.app/.MainActivity",
            ),
        ]
        md = build_markdown(self.meta, steps)
        self.assertNotIn("(540, 1200)", md)
        self.assertIn("### Экран «Вход» • Фрагмент «LoginFragment»", md)
        self.assertIn(
            "1. **16:50:23** — Нажал на кнопку «Войти» → открылся экран «Главная»",
            md,
        )
        self.assertIn("### Экран «Главная»", md)
        self.assertIn("2. **16:50:23** — Нажал на кнопку «Далее»", md)

        text = build_text(self.meta, steps)
        self.assertNotIn("(540, 1200)", text)
        self.assertIn("=== Экран «Вход» • Фрагмент «LoginFragment» ===", text)
        self.assertIn("1. [16:50:23] Нажал на кнопку «Войти»", text)

        html = build_html(self.meta, steps)
        self.assertNotIn("(540, 1200)", html)
        self.assertIn("Экран «Вход» • Фрагмент «LoginFragment»", html)
        self.assertIn("screen-group", html)

    def test_markdown_escapes_table_pipes(self) -> None:
        meta = make_meta(title="Тема | с pipe", configuration="Конф | с pipe")
        md = build_markdown(meta, [])
        self.assertIn("# Тема | с pipe", md)
        self.assertIn("| Конфигурация | Конф \\| с pipe |", md)
        self.assertNotIn("Git-репозиторий", md)
        self.assertNotIn("C:/work/example-app", md)

    def test_expected_and_actual_result_sections(self) -> None:
        meta = make_meta(
            expected_result="Открылся экран «Главная»",
            actual_result="Остался экран входа",
        )
        md = build_markdown(meta, [])
        self.assertIn("## Ожидаемый результат", md)
        self.assertIn("Открылся экран «Главная»", md)
        self.assertIn("## Фактический результат", md)
        self.assertIn("Остался экран входа", md)
        text = build_text(meta, [])
        self.assertIn("ОЖИДАЕМЫЙ РЕЗУЛЬТАТ", text)
        self.assertIn("ФАКТИЧЕСКИЙ РЕЗУЛЬТАТ", text)
        html = build_html(meta, [])
        self.assertIn("Ожидаемый результат", html)
        self.assertIn("Фактический результат", html)
        self.assertIn("Остался экран входа", html)

    def test_expected_and_actual_result_are_optional(self) -> None:
        meta = make_meta(expected_result="", actual_result="")
        md = build_markdown(meta, [])
        self.assertNotIn("## Ожидаемый результат", md)
        self.assertNotIn("## Фактический результат", md)
        text = build_text(meta, [])
        self.assertNotIn("ОЖИДАЕМЫЙ РЕЗУЛЬТАТ", text)
        self.assertNotIn("ФАКТИЧЕСКИЙ РЕЗУЛЬТАТ", text)
        html = build_html(meta, [])
        self.assertNotIn("Ожидаемый результат", html)
        self.assertNotIn("Фактический результат", html)

    def test_html_escapes_user_content_and_embeds_image(self) -> None:
        image = "data:image/png;base64," + base64.b64encode(PNG).decode("ascii")
        html = build_html(self.meta, self.steps, {0: image, 1: image})
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertNotIn("<b>с тегом</b>", html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html)
        self.assertIn("&lt;b&gt;с тегом&lt;/b&gt;", html)
        self.assertIn("Версия Android", html)
        self.assertIn("15 (API 35)", html)
        self.assertIn("1.2.3 (versionCode 45)", html)
        self.assertIn("feature/login", html)
        self.assertIn("abcdef1 (abcdef1234567890abcdef1234567890abcdef12)", html)
        self.assertIn("data:image/png;base64,", html)
        self.assertIn("Шаг 1", html)
        self.assertIn("Шаг 2", html)
        self.assertIn('lang="ru"', html)
        self.assertNotIn("Состояние рабочей копии", html)
        self.assertNotIn("Дата формирования", html)
        self.assertNotIn("Сформировано:", html)

    def test_html_without_steps(self) -> None:
        html = build_html(self.meta, [])
        self.assertIn("Шаги не записаны.", html)


class ExportTests(unittest.TestCase):
    def test_export_creates_files_and_zip(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ath_report_") as tmp:
            screenshot = Path(tmp) / "source.png"
            screenshot.write_bytes(PNG)
            meta = make_meta()
            steps = [
                Step("tap", "Тап: (540, 1200)", MOMENT, screenshot_path=str(screenshot)),
                Step("key", "Нажата кнопка: Назад", MOMENT),
                Step("manual", "Шаг с отсутствующим скриншотом", MOMENT, screenshot_path=str(Path(tmp) / "missing.png")),
            ]
            out_dir = Path(tmp) / "out"
            result = export_report(out_dir, meta, steps)
            self.assertEqual(result.directory, out_dir)
            self.assertEqual(result.screenshot_count, 1)
            self.assertTrue(result.markdown.is_file())
            self.assertTrue(result.html.is_file())
            self.assertTrue(result.text and result.text.is_file())
            self.assertTrue(result.archive and result.archive.is_file())
            self.assertEqual((out_dir / "screenshots" / "step-001.png").read_bytes(), PNG)
            self.assertFalse((out_dir / "screenshots" / "step-003.png").exists())

            md = result.markdown.read_text(encoding="utf-8")
            self.assertIn("![Шаг 1](screenshots/step-001.png)", md)
            self.assertIn("3. **16:50:23** — Шаг с отсутствующим скриншотом", md)
            self.assertNotIn("![Шаг 3]", md)
            self.assertNotIn(b"\r\n", result.markdown.read_bytes())

            html = result.html.read_text(encoding="utf-8")
            self.assertIn("data:image/png;base64," + base64.b64encode(PNG).decode("ascii"), html)
            self.assertEqual(html.count("data:image/png;base64,"), 1)

            with zipfile.ZipFile(result.archive) as bundle:
                self.assertEqual(
                    sorted(bundle.namelist()),
                    [
                        "bug-report.html",
                        "bug-report.md",
                        "bug-report.txt",
                        "screenshots/step-001.png",
                    ],
                )
                self.assertEqual(bundle.read("bug-report.md"), result.markdown.read_bytes())
                self.assertEqual(bundle.read("bug-report.txt"), result.text.read_bytes())

    def test_export_utf8_and_crlf_safe(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ath_report_") as tmp:
            meta = make_meta(title="Ошибка входа", description="Описание с «ёлочками»")
            out_dir = Path(tmp) / "out"
            export_report(out_dir, meta, [Step("tap", "Тап", MOMENT)])
            md = (out_dir / "bug-report.md").read_text(encoding="utf-8")
            html = (out_dir / "bug-report.html").read_text(encoding="utf-8")
            text = (out_dir / "bug-report.txt").read_text(encoding="utf-8")
            self.assertIn("Ошибка входа", md)
            self.assertIn("Описание с «ёлочками»", md)
            self.assertIn("Ошибка входа", html)
            self.assertIn("Ошибка входа", text)
            self.assertIn("Описание с «ёлочками»", text)
            self.assertNotIn(b"\r\n", (out_dir / "bug-report.md").read_bytes())
            self.assertNotIn(b"\r\n", (out_dir / "bug-report.html").read_bytes())
            self.assertNotIn(b"\r\n", (out_dir / "bug-report.txt").read_bytes())

    def test_export_attaches_logcat_to_folder_and_zip(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ath_report_") as tmp:
            meta = make_meta()
            steps = [Step("key", "Нажата кнопка: Назад", MOMENT)]
            out_dir = Path(tmp) / "out"
            log = "12-15 11:00:00.000  100  200 I TestApp: line\r\n12-15 11:00:01.000  100  200 E TestApp: error\r\n"
            result = export_report(out_dir, meta, steps, logcat_text=log)
            self.assertTrue(result.logcat and result.logcat.is_file())
            self.assertEqual(result.logcat, out_dir / "logcat.txt")
            content = result.logcat.read_text(encoding="utf-8")
            self.assertIn("TestApp: line", content)
            self.assertIn("TestApp: error", content)
            self.assertNotIn("\r", content)
            with zipfile.ZipFile(result.archive) as bundle:
                self.assertIn("logcat.txt", bundle.namelist())
                self.assertEqual(bundle.read("logcat.txt"), result.logcat.read_bytes())

    def test_export_attaches_logcat_from_file(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ath_report_") as tmp:
            source = Path(tmp) / "session-logcat.txt"
            source.write_text("line from recorder\n", encoding="utf-8")
            out_dir = Path(tmp) / "out"
            result = export_report(out_dir, make_meta(), [], logcat_path=source)
            self.assertTrue(result.logcat and result.logcat.is_file())
            self.assertEqual(result.logcat.read_text(encoding="utf-8"), "line from recorder\n")

    def test_export_keeps_stable_screenshot_state(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ath_report_") as tmp:
            source = Path(tmp) / "source.png"
            source.write_bytes(PNG)
            step = Step("tap", "Тап", MOMENT, screenshot_path=str(source))
            result = export_report(Path(tmp) / "out", make_meta(), [step])
            self.assertEqual(len(result.screenshots), 1)
            exported = result.screenshots[0]
            self.assertEqual(exported.step_index, 0)
            self.assertEqual(exported.display_number, 1)
            self.assertEqual(exported.path, result.directory / "screenshots" / "step-001.png")
            self.assertEqual(exported.path.read_bytes(), PNG)
            self.assertEqual(exported.data, PNG)


class ScreenshotCollectionTests(unittest.TestCase):
    def test_collects_user_screenshots_in_report_order(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ath_shot_") as tmp:
            first = Path(tmp) / "first.png"
            first.write_bytes(PNG)
            second = Path(tmp) / "second.png"
            second.write_bytes(PNG)
            steps = [
                Step("tap", "Сырой", MOMENT, screenshot_path=str(first), raw_only=True),
                Step("tap", "Без скриншота", MOMENT),
                Step("manual", "Ручной", MOMENT, screenshot_path=str(first)),
                Step("key", "Нет файла", MOMENT, screenshot_path=str(Path(tmp) / "missing.png")),
                Step("manual", "Второй ручной", MOMENT, screenshot_path=str(second)),
            ]
            screenshots = collect_report_screenshots(steps)
            self.assertEqual(
                [(shot.step_index, shot.display_number) for shot in screenshots],
                [(2, 2), (4, 4)],
            )
            self.assertTrue(all(isinstance(shot, ReportScreenshot) for shot in screenshots))
            self.assertEqual(screenshots[0].extension, ".png")
            self.assertEqual(screenshots[0].mime, "image/png")
            self.assertTrue(image_data_uri(screenshots[0]).startswith("data:image/png;base64,"))


class RichTextTests(unittest.TestCase):
    def test_rtf_embeds_screenshots_and_unicode(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ath_rtf_") as tmp:
            screenshot = Path(tmp) / "step.png"
            screenshot.write_bytes(PNG)
            steps = [
                Step(
                    "manual",
                    'Шаг с фигурными {скобками} и слэшем \\',
                    MOMENT,
                    screenshot_path=str(screenshot),
                ),
                Step("tap", "RAW ONLY", MOMENT, raw_only=True),
            ]
            rtf = build_rtf(make_meta(), steps)
            self.assertTrue(rtf.isascii())
            self.assertTrue(rtf.startswith("{\\rtf1"))
            self.assertTrue(rtf.endswith("}"))
            self.assertIn("\\pngblip", rtf)
            self.assertIn(PNG.hex()[:64], rtf)
            self.assertIn("\\u1053?", rtf)
            self.assertIn("\\{", rtf)
            self.assertIn("\\\\", rtf)
            self.assertNotIn("RAW ONLY", rtf)
            self.assertNotIn("\\b", rtf)
            self.assertNotIn("\\fs28", rtf)
            self.assertNotIn("\\i", rtf)

    def test_rtf_without_screenshots_has_no_picture_group(self) -> None:
        rtf = build_rtf(make_meta(), [Step("tap", "Тап", MOMENT)])
        self.assertNotIn("\\pict", rtf)
        self.assertNotIn("\\pngblip", rtf)
        self.assertTrue(rtf.isascii())

    def test_clipboard_html_is_plain_and_references_real_image_file(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ath_clip_") as tmp:
            screenshot = Path(tmp) / "step.png"
            screenshot.write_bytes(PNG)
            steps = [
                Step(
                    "manual",
                    'Шаг <b>с тегом</b> & "кавычками"',
                    MOMENT,
                    screenshot_path=str(screenshot),
                )
            ]
            html = build_clipboard_html(make_meta(), steps)
            self.assertTrue(html.startswith("<html><body>"))
            self.assertIn("data:image/png;base64,", html)
            self.assertIn(screenshot.resolve().as_uri(), html)
            self.assertIn("<img ", html)
            self.assertIn("<!--[if !mso]><!--><img src=\"data:image/png;base64,", html)
            self.assertIn("<!--[if mso]><img src=\"file:", html)
            self.assertIn("&lt;b&gt;с тегом&lt;/b&gt;", html)
            self.assertNotIn("<style", html)
            self.assertNotIn("<table", html)
            self.assertNotIn("<h1", html)
            self.assertNotIn("<b>", html)
            self.assertNotIn("class=", html)

            # Браузерный/1С-редактор видит только ветку с data URI,
            # а MSO-ветка с локальным файлом остаётся комментарием.
            parser = _HtmlImageCollector()
            parser.feed(html)
            self.assertEqual(len(parser.images), 1)
            self.assertTrue(parser.images[0]["src"].startswith("data:image/png;base64,"))

    def test_clipboard_html_without_screenshots_has_no_images(self) -> None:
        html = build_clipboard_html(make_meta(), [Step("tap", "Тап", MOMENT)])
        self.assertNotIn("<img", html)
        self.assertIn("ШАГИ ВОСПРОИЗВЕДЕНИЯ", html)


class ExportDirectoryTests(unittest.TestCase):
    def test_unique_directory_names(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ath_dir_") as tmp:
            parent = Path(tmp)
            first = create_export_directory(parent, "com.example.app", MOMENT)
            second = create_export_directory(parent, "com.example.app", MOMENT)
            self.assertEqual(first.name, "bugreport_com.example.app_20261214_165023")
            self.assertEqual(second.name, "bugreport_com.example.app_20261214_165023_2")
            self.assertTrue(first.is_dir())
            self.assertTrue(second.is_dir())

    def test_unsafe_package_is_sanitized(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ath_dir_") as tmp:
            directory = create_export_directory(Path(tmp), 'com/evil:name?', MOMENT)
            self.assertNotIn("/", directory.name)
            self.assertNotIn(":", directory.name)
            self.assertNotIn("?", directory.name)


if __name__ == "__main__":
    unittest.main()
