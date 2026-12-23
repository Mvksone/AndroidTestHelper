"""Сквозной тест GUI: подключение (fake adb) → запись → просмотр → экспорт."""

from __future__ import annotations

import base64
import os
import re
import tempfile
import threading
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import unquote, urlparse
from urllib.request import url2pathname

from android_test_helper import __version__ as APP_VERSION
from android_test_helper.config import AppConfig, save_config
from android_test_helper.gui import AndroidTestHelperApp
from android_test_helper.models import (
    AndroidInfo,
    AppInfo,
    Device,
    DisplayInfo,
    GitInfo,
    TouchConfig,
)
from android_test_helper.updater import UpdateResult

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4"
    "nGP4z8DwHwAFAAH/iZk9HQAAAABJRU5ErkJggg=="
)
UI_XML = (
    "<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>"
    '<hierarchy rotation="0"><node index="0" text="" resource-id="" '
    'class="android.widget.FrameLayout" package="com.example.app" '
    'bounds="[0,0][1080,2400]">'
    '<node index="0" text="Вход" resource-id="com.example.app:id/title" '
    'class="android.widget.TextView" package="com.example.app" '
    'bounds="[40,100][900,180]" />'
    '<node index="1" text="Войти" resource-id="com.example.app:id/login_button" '
    'class="android.widget.Button" package="com.example.app" clickable="true" '
    'focusable="true" bounds="[100,1000][980,1400]" />'
    "</node></hierarchy>"
)
LOGCAT_LINES = [
    "12-15 11:00:00.000  100  200 I TestApp: log line from recording\n"
]


def ev(event_type: str, code: str, value, ts: float) -> str:
    return f"[  {ts:.6f}] /dev/input/event2: {event_type:<12} {code:<20} {value & 0xFFFFFFFF:08x}"


def tap_lines() -> list[str]:
    return [
        ev("EV_ABS", "ABS_MT_TRACKING_ID", 0, 1.0),
        ev("EV_ABS", "ABS_MT_POSITION_X", 0x4000, 1.0),
        ev("EV_ABS", "ABS_MT_POSITION_Y", 0x4000, 1.0),
        ev("EV_SYN", "SYN_REPORT", 0, 1.0),
        ev("EV_ABS", "ABS_MT_TRACKING_ID", -1, 1.1),
        ev("EV_SYN", "SYN_REPORT", 0, 1.1),
    ]


class Stream:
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
        self._release.wait(5.0)
        raise StopIteration


class Proc:
    def __init__(self, lines: list[str]) -> None:
        self._release = threading.Event()
        self.stdout = Stream(lines, self._release)
        self.returncode = None

    def poll(self):
        return self.returncode

    def terminate(self):
        self.returncode = 0
        self._release.set()

    def kill(self):
        self.returncode = -9
        self._release.set()


class FakeClient:
    def __init__(self) -> None:
        self.procs: list[Proc] = []
        self.logcat_procs: list[Proc] = []

    def list_devices(self):
        return [Device(serial="emulator-5554", state="device", model="Pixel 7")]

    def list_packages(self, serial):
        return ["com.example.app", "com.other.app"]

    def get_android_info(self, serial):
        return AndroidInfo(version="15", api_level="35", model="Pixel 7")

    def get_app_info(self, serial, package):
        return AppInfo(package=package, version_name="1.2.3", version_code="45")

    def get_display_info(self, serial):
        return DisplayInfo(1080, 2400, 0)

    def get_touch_config(self, serial):
        return TouchConfig(x_min=0, x_max=32767, y_min=0, y_max=32767)

    def start_getevent(self, serial):
        proc = Proc(tap_lines())
        self.procs.append(proc)
        return proc

    def dump_ui_hierarchy(self, serial):
        return UI_XML

    def start_logcat(self, serial):
        proc = Proc(LOGCAT_LINES)
        self.logcat_procs.append(proc)
        return proc

    def screencap_png(self, serial):
        return PNG


class FakeGuiHelper:
    def __init__(self) -> None:
        self.on_event = None
        self.on_state = None
        self.started = False
        self.stopped = False
        self.connected = False

    def start(self, on_event, on_state=None) -> None:
        self.on_event = on_event
        self.on_state = on_state
        self.started = True
        self._set_connected(True)

    def stop(self) -> None:
        self.stopped = True
        self._set_connected(False)

    def is_service_enabled(self) -> bool:
        return True

    def request_snapshot(self, timeout: float = 3.0):
        return UI_XML

    def _set_connected(self, connected: bool) -> None:
        self.connected = bool(connected)
        if self.on_state is not None:
            self.on_state(self.connected)


class FakeClientWithHelper(FakeClient):
    def __init__(self) -> None:
        super().__init__()
        self.helpers: list[FakeGuiHelper] = []
        self.installed_apks: list[tuple[str, str]] = []
        self.enabled_helpers: list[str] = []

    def create_helper_client(self, serial):
        helper = FakeGuiHelper()
        self.helpers.append(helper)
        return helper

    def install_apk(self, serial: str, apk_path: str) -> str:
        self.installed_apks.append((serial, apk_path))
        return "Success"

    def enable_helper_service(self, serial: str) -> None:
        self.enabled_helpers.append(serial)


COMMIT = "abcdef1234567890abcdef1234567890abcdef12"


def fake_git(project_path: str) -> GitInfo:
    return GitInfo(
        repo_path=project_path,
        branch="feature/login",
        commit=COMMIT,
        short_commit=COMMIT[:7],
        dirty=False,
    )


def pump(root: tk.Tk, predicate, timeout: float = 6.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        root.update()
        if predicate():
            return True
        time.sleep(0.02)
    root.update()
    return bool(predicate())


def clipboard_image_path(html: str) -> Path | None:
    match = re.search(r'<img[^>]+src="(file:[^"]+)"', html)
    if match is None:
        return None
    parsed = urlparse(match.group(1))
    if parsed.scheme != "file":
        return None
    return Path(url2pathname(unquote(parsed.path)))


@unittest.skipIf(not hasattr(tk, "Tk"), "Tkinter недоступен")
class GuiWorkflowTests(unittest.TestCase):
    def test_connection_recording_and_export(self) -> None:
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Нет графического окружения для Tk: {exc}")
        root.withdraw()
        with tempfile.TemporaryDirectory(prefix="ath_gui_") as tmp:
            tmp_path = Path(tmp)
            fake_adb = tmp_path / ("adb.exe" if os.name == "nt" else "adb")
            fake_adb.write_bytes(b"fake")
            config_path = tmp_path / "settings.json"
            save_config(
                AppConfig(
                    adb_path=str(fake_adb),
                    device_serial="emulator-5554",
                    package_name="com.example.app",
                    project_path=str(tmp_path / "repo"),
                ),
                config_path,
            )
            client = FakeClient()
            export_parent = tmp_path / "exports"
            export_parent.mkdir()
            errors: list[str] = []

            def record_error(title, message, **kwargs):
                errors.append(f"{title}: {message}")

            with (
                patch("android_test_helper.gui.filedialog.askdirectory", return_value=str(export_parent)),
                patch("android_test_helper.gui.messagebox.askyesno", return_value=False),
                patch("android_test_helper.gui.messagebox.showerror", side_effect=record_error),
                patch("android_test_helper.gui.messagebox.showwarning", side_effect=record_error),
                patch("android_test_helper.gui.messagebox.showinfo", side_effect=record_error),
            ):
                app = AndroidTestHelperApp(
                    root,
                    config_path=config_path,
                    auto_refresh=False,
                    client_factory=lambda path: client,
                    git_reader=fake_git,
                    adb_finder=lambda: str(fake_adb),
                )
                try:
                    self.assertFalse(app._recording)
                    # Выбор режима захвата UI тестировщику недоступен и не нужен.
                    self.assertFalse(hasattr(app, "ui_mode_combo"))
                    self.assertEqual(str(app.start_button["state"]), "normal")
                    self.assertEqual(str(app.stop_button["state"]), "disabled")

                    app._startup()
                    self.assertTrue(
                        pump(root, lambda: app.header_values["branch"].cget("text") == "feature/login"),
                        app.message_label.cget("text"),
                    )
                    self.assertIn("Android 15", app.header_values["android"].cget("text"))
                    self.assertIn("1.2.3", app.header_values["app"].cget("text"))
                    self.assertEqual(app.header_values["commit"].cget("text"), "abcdef1")

                    app.title_var.set("Не сохраняется вход")
                    app.description_text.insert("1.0", "Открыть приложение и нажать «Войти»")
                    app.expected_text.insert("1.0", "Открывается главный экран")
                    app.actual_text.insert("1.0", "Остаётся экран входа")
                    app.platform_version_var.set("8.3.27.1859")
                    app.configuration_var.set("Управление торговлей 11.5")
                    app.ib_type_var.set("Клиент-серверная")
                    app.login_password_var.set("admin/admin")
                    app.dt_path_var.set("C:/DT")

                    app.start_recording()
                    self.assertTrue(
                        pump(root, lambda: app._recording and app._displayed_count == 1),
                        f"message={app.message_label.cget('text')} errors={errors} "
                        f"recording={app._recording} displayed={app._displayed_count} "
                        f"recorder={app._recorder}",
                    )
                    self.assertIn("Запись", app.status_label.cget("text"))
                    user_ids = app.user_steps_tree.get_children()
                    raw_ids = app.raw_steps_tree.get_children()
                    self.assertIn("group-human-0", user_ids)
                    self.assertIn("group-raw-0", raw_ids)
                    self.assertEqual(
                        app.user_steps_tree.item("group-human-0", "values")[2],
                        "Экран «Вход»",
                    )
                    self.assertEqual(
                        [iid for iid in user_ids if not str(iid).startswith("group-")],
                        ["0"],
                    )
                    self.assertEqual(
                        [iid for iid in raw_ids if not str(iid).startswith("group-")],
                        ["0"],
                    )
                    values = app.user_steps_tree.item("0", "values")
                    self.assertEqual(values[0], "1")
                    self.assertEqual(values[2], "Нажал на кнопку «Войти»")
                    raw_values = app.raw_steps_tree.item("0", "values")
                    self.assertEqual(
                        raw_values[2],
                        "Тап: кнопка «Войти» (resource-id: com.example.app:id/login_button)",
                    )
                    tab_titles = [
                        app.steps_notebook.tab(tab, "text")
                        for tab in app.steps_notebook.tabs()
                    ]
                    self.assertEqual(
                        tab_titles, ["Пользовательские шаги", "Сырые шаги"]
                    )
                    app.set_steps_view("raw")
                    self.assertEqual(app.steps_notebook.select(), str(app.raw_tab))
                    app.set_steps_view("human")
                    self.assertEqual(app.steps_notebook.select(), str(app.user_tab))

                    app.stop_recording()
                    self.assertFalse(app._recording)
                    self.assertEqual(str(app.stop_button["state"]), "disabled")
                    self.assertTrue(pump(root, lambda: "остановлена" in app.status_label.cget("text")))
                    self.assertIsNone(
                        app._recorder.snapshot_steps()[0].screenshot_path
                    )
                    self.assertEqual(
                        app.screenshot_button.cget("text"),
                        "Сделать скриншот",
                    )
                    app.user_steps_tree.selection_set("0")
                    app.take_screenshot()
                    self.assertTrue(
                        pump(
                            root,
                            lambda: app._recorder.snapshot_steps()[0].screenshot_path
                            is not None,
                        )
                    )

                    # Без заголовка отчёт не формируется ни для просмотра, ни для экспорта.
                    app.title_var.set("   ")
                    app.preview_report()
                    self.assertIsNone(app._preview_dialog)
                    self.assertIn("Заголовок", app.message_label.cget("text"))
                    self.assertIsNone(app._last_export)
                    app.export_report()
                    self.assertIsNone(app._last_export)
                    self.assertIn("Заголовок", app.message_label.cget("text"))
                    app.title_var.set("Не сохраняется вход")

                    # Форму просмотра можно открыть до экспорта: отчёт строится
                    # из текущих шагов, а копирование включает скриншоты.
                    self.assertIsNone(app._last_export)
                    app.preview_report()
                    self.assertTrue(
                        pump(
                            root,
                            lambda: not app._busy and app._preview_dialog is not None,
                        ),
                        app.message_label.cget("text"),
                    )
                    before_export = app._preview_dialog
                    assert before_export is not None
                    before_text = before_export.text.get("1.0", "end")
                    self.assertIn("Нажал на кнопку «Войти»", before_text)
                    self.assertIn("Скриншот шага 1", before_text)
                    self.assertEqual(len(before_export._photos), 1)
                    with patch(
                        "android_test_helper.report_preview.copy_rich_clipboard",
                        return_value=True,
                    ) as before_clipboard:
                        before_export.copy_report()
                        root.update()
                    before_copied = before_clipboard.call_args.kwargs
                    self.assertIn("<img ", before_copied["html"])
                    self.assertIn('src="file:///', before_copied["html"])
                    copied_image = clipboard_image_path(before_copied["html"])
                    self.assertIsNotNone(copied_image)
                    assert copied_image is not None
                    self.assertTrue(copied_image.is_file())
                    self.assertIn("data:image/png;base64,", before_copied["html"])
                    self.assertNotIn("<style", before_copied["html"])
                    self.assertNotIn("<table", before_copied["html"])
                    self.assertIn("\\pngblip", before_copied["rtf"])
                    self.assertNotIn("\\fs28", before_copied["rtf"])
                    self.assertNotIn("\\b", before_copied["rtf"])
                    self.assertEqual(list(export_parent.iterdir()), [])

                    app.export_report()
                    self.assertTrue(
                        pump(root, lambda: app._last_export is not None and not app._busy),
                        app.message_label.cget("text"),
                    )
                    self.assertIsNotNone(app._last_export)
                    assert app._last_export is not None
                    self.assertTrue(app._last_export.is_dir())
                    md_path = app._last_export / "bug-report.md"
                    html_path = app._last_export / "bug-report.html"
                    txt_path = app._last_export / "bug-report.txt"
                    logcat_path = app._last_export / "logcat.txt"
                    zip_path = app._last_export / "bug-report.zip"
                    self.assertTrue(md_path.is_file())
                    self.assertTrue(html_path.is_file())
                    self.assertTrue(txt_path.is_file())
                    self.assertTrue(logcat_path.is_file())
                    self.assertTrue(zip_path.is_file())
                    md = md_path.read_text(encoding="utf-8")
                    self.assertIn("| Версия Android | 15 (API 35) |", md)
                    self.assertIn("| Версия приложения | 1.2.3 (versionCode 45) |", md)
                    self.assertIn("| Ветка | feature/login |", md)
                    self.assertIn(f"| Коммит | abcdef1 ({COMMIT}) |", md)
                    self.assertIn("| Версия платформы | 8.3.27.1859 |", md)
                    self.assertIn("| Конфигурация | Управление торговлей 11.5 |", md)
                    self.assertIn("| Тип ИБ | Клиент-серверная |", md)
                    self.assertIn("| Лог/пар | admin/admin |", md)
                    self.assertIn("| Путь к ДТ | C:/DT |", md)
                    self.assertNotIn("Git-репозиторий", md)
                    self.assertNotIn(str(tmp_path / "repo"), md)
                    self.assertNotIn("Состояние рабочей копии", md)
                    self.assertNotIn("Дата формирования", md)
                    self.assertIn("## Ожидаемый результат", md)
                    self.assertIn("Открывается главный экран", md)
                    self.assertIn("## Фактический результат", md)
                    self.assertIn("Остаётся экран входа", md)
                    self.assertIn("Не сохраняется вход", md)
                    self.assertIn("Нажал на кнопку «Войти»", md)
                    self.assertIn(
                        "Нажал на кнопку «Войти»", txt_path.read_text(encoding="utf-8")
                    )
                    self.assertIn(
                        "log line from recording", logcat_path.read_text(encoding="utf-8")
                    )
                    self.assertTrue((app._last_export / "screenshots" / "step-001.png").is_file())
                    self.assertEqual(app.header_values["branch"].cget("text"), "feature/login")
                    self.assertIn("Баг-репорт сохранён", app.message_label.cget("text"))
                    self.assertTrue(errors == [], errors)

                    # После экспорта открывается отдельная форма просмотра
                    # с текстом отчёта и встроенными скриншотами.
                    preview = app._preview_dialog
                    self.assertIsNotNone(preview)
                    assert preview is not None
                    root.update()
                    preview_text = preview.text.get("1.0", "end")
                    self.assertIn("Не сохраняется вход", preview_text)
                    self.assertIn("Нажал на кнопку «Войти»", preview_text)
                    self.assertIn("Скриншот шага 1", preview_text)
                    self.assertEqual(len(preview._photos), 1)
                    self.assertEqual(str(app.preview_button["state"]), "normal")
                    with patch(
                        "android_test_helper.report_preview.copy_rich_clipboard",
                        return_value=True,
                    ) as clipboard_writer:
                        preview.copy_report()
                        root.update()
                    copied = clipboard_writer.call_args.kwargs
                    self.assertIn("<img ", copied["html"])
                    self.assertIn('src="file:///', copied["html"])
                    copied_image = clipboard_image_path(copied["html"])
                    self.assertIsNotNone(copied_image)
                    assert copied_image is not None
                    self.assertTrue(copied_image.is_file())
                    self.assertIn("data:image/png;base64,", copied["html"])
                    self.assertNotIn("<style", copied["html"])
                    self.assertNotIn("<table", copied["html"])
                    self.assertIn("\\pngblip", copied["rtf"])
                    self.assertNotIn("\\fs28", copied["rtf"])
                    self.assertNotIn("\\b", copied["rtf"])
                    self.assertIn("Нажал на кнопку «Войти»", copied["text"])
                    self.assertIn(
                        "Баг-репорт скопирован",
                        preview.status_label.cget("text"),
                    )

                    # повторный экспорт того же сеанса создаёт новую папку
                    first_dir = app._last_export
                    app.export_report()
                    self.assertTrue(pump(root, lambda: app._last_export != first_dir and not app._busy))
                    self.assertNotEqual(app._last_export, first_dir)
                    self.assertIsNotNone(app._preview_dialog)
                    self.assertIsNot(app._preview_dialog, preview)

                    # Кнопки редактирования и удаления пользовательского шага
                    recorder = app._recorder
                    assert recorder is not None
                    recorder.add_manual_step("Ручной шаг", False)
                    app._refresh_steps(recorder.snapshot_steps())
                    app.user_steps_tree.selection_set("1")
                    root.update()
                    self.assertEqual(str(app.edit_step_button["state"]), "normal")
                    self.assertEqual(str(app.delete_step_button["state"]), "normal")
                    self.assertTrue(app.user_steps_tree.bind("<F2>"))
                    self.assertTrue(app.user_steps_tree.bind("<Delete>"))
                    with patch.object(
                        app,
                        "_open_step_text_dialog",
                        return_value=("Изменённый ручной шаг", False),
                    ):
                        app.edit_selected_step()
                    self.assertEqual(
                        recorder.snapshot_steps()[1].custom_description,
                        "Изменённый ручной шаг",
                    )
                    self.assertEqual(
                        app.user_steps_tree.item("1", "values")[2],
                        "Изменённый ручной шаг",
                    )
                    app.user_steps_tree.selection_set("1")
                    with patch(
                        "android_test_helper.gui.messagebox.askyesno",
                        return_value=True,
                    ):
                        app.delete_selected_step()
                    self.assertEqual(recorder.step_count(), 1)
                    self.assertEqual(
                        [
                            iid
                            for iid in app.user_steps_tree.get_children()
                            if not str(iid).startswith("group-")
                        ],
                        ["0"],
                    )
                    self.assertEqual(str(app.delete_step_button["state"]), "disabled")
                finally:
                    if not app._closed:
                        app._on_close()
            self.assertFalse(app._recording)
        try:
            root.destroy()
        except tk.TclError:
            pass

    def test_helper_connection_indicator(self) -> None:
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Нет графического окружения для Tk: {exc}")
        root.withdraw()
        with tempfile.TemporaryDirectory(prefix="ath_gui_helper_") as tmp:
            tmp_path = Path(tmp)
            fake_adb = tmp_path / ("adb.exe" if os.name == "nt" else "adb")
            fake_adb.write_bytes(b"fake")
            config_path = tmp_path / "settings.json"
            save_config(
                AppConfig(
                    adb_path=str(fake_adb),
                    device_serial="emulator-5554",
                    package_name="com.example.app",
                    project_path=str(tmp_path / "repo"),
                ),
                config_path,
            )
            client = FakeClientWithHelper()
            errors: list[str] = []

            def record_error(title, message, **kwargs):
                errors.append(f"{title}: {message}")

            with (
                patch("android_test_helper.gui.messagebox.askyesno", return_value=False),
                patch("android_test_helper.gui.messagebox.showerror", side_effect=record_error),
                patch("android_test_helper.gui.messagebox.showwarning", side_effect=record_error),
                patch("android_test_helper.gui.messagebox.showinfo", side_effect=record_error),
            ):
                app = AndroidTestHelperApp(
                    root,
                    config_path=config_path,
                    auto_refresh=False,
                    client_factory=lambda path: client,
                    git_reader=fake_git,
                    adb_finder=lambda: str(fake_adb),
                )
                try:
                    app._startup()
                    self.assertTrue(
                        pump(root, lambda: len(client.helpers) == 1),
                        app.message_label.cget("text"),
                    )
                    monitor = client.helpers[0]
                    self.assertTrue(monitor.started)
                    self.assertTrue(
                        pump(
                            root,
                            lambda: app.helper_status_label.cget("text") == "● Подключён",
                        )
                    )

                    monitor._set_connected(False)
                    self.assertTrue(
                        pump(
                            root,
                            lambda: app.helper_status_label.cget("text") == "○ Не подключён",
                        )
                    )
                    monitor._set_connected(True)
                    self.assertTrue(
                        pump(
                            root,
                            lambda: app.helper_status_label.cget("text") == "● Подключён",
                        )
                    )

                    app.start_recording()
                    self.assertTrue(
                        pump(root, lambda: app._recording),
                        f"message={app.message_label.cget('text')} errors={errors}",
                    )
                    self.assertTrue(monitor.stopped)
                    self.assertEqual(len(client.helpers), 2)
                    self.assertTrue(client.helpers[1].started)
                    self.assertIn("Подключён", app.helper_status_label.cget("text"))

                    app.stop_recording()
                    self.assertTrue(
                        pump(root, lambda: len(client.helpers) == 3),
                        f"errors={errors}",
                    )
                    self.assertTrue(client.helpers[1].stopped)
                    self.assertTrue(client.helpers[2].started)
                    self.assertTrue(
                        pump(
                            root,
                            lambda: "Подключён" in app.helper_status_label.cget("text"),
                        )
                    )
                    self.assertEqual(errors, [])
                finally:
                    if not app._closed:
                        app._on_close()
        try:
            root.destroy()
        except tk.TclError:
            pass

    def test_install_helper_button(self) -> None:
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Нет графического окружения для Tk: {exc}")
        root.withdraw()
        with tempfile.TemporaryDirectory(prefix="ath_gui_install_") as tmp:
            tmp_path = Path(tmp)
            fake_adb = tmp_path / ("adb.exe" if os.name == "nt" else "adb")
            fake_adb.write_bytes(b"fake")
            fake_apk = tmp_path / "AthAccessibilityHelper-1.0.apk"
            fake_apk.write_bytes(b"fake-apk")
            config_path = tmp_path / "settings.json"
            save_config(
                AppConfig(
                    adb_path=str(fake_adb),
                    device_serial="emulator-5554",
                    package_name="com.example.app",
                    project_path=str(tmp_path / "repo"),
                ),
                config_path,
            )
            client = FakeClientWithHelper()
            errors: list[str] = []

            def record_error(title, message, **kwargs):
                errors.append(f"{title}: {message}")

            with (
                patch("android_test_helper.gui.find_helper_apk", return_value=fake_apk),
                patch("android_test_helper.gui.messagebox.askyesno", return_value=False),
                patch("android_test_helper.gui.messagebox.showerror", side_effect=record_error),
                patch("android_test_helper.gui.messagebox.showwarning", side_effect=record_error),
                patch("android_test_helper.gui.messagebox.showinfo", side_effect=record_error),
            ):
                app = AndroidTestHelperApp(
                    root,
                    config_path=config_path,
                    auto_refresh=False,
                    client_factory=lambda path: client,
                    git_reader=fake_git,
                    adb_finder=lambda: str(fake_adb),
                )
                try:
                    app._startup()
                    self.assertTrue(
                        pump(root, lambda: len(client.helpers) == 1),
                        app.message_label.cget("text"),
                    )
                    self.assertEqual(str(app.helper_install_button["state"]), "normal")
                    monitor = client.helpers[0]

                    app.install_helper()
                    self.assertTrue(
                        pump(
                            root,
                            lambda: client.installed_apks
                            and not app._busy
                            and len(client.helpers) == 2,
                        ),
                        f"message={app.message_label.cget('text')} errors={errors}",
                    )
                    self.assertEqual(
                        client.installed_apks,
                        [("emulator-5554", str(fake_apk))],
                    )
                    self.assertEqual(client.enabled_helpers, ["emulator-5554"])
                    self.assertTrue(monitor.stopped)
                    self.assertTrue(client.helpers[1].started)
                    self.assertTrue(
                        pump(
                            root,
                            lambda: app.helper_status_label.cget("text") == "● Подключён",
                        )
                    )
                    self.assertIn("установлен и включён", app.message_label.cget("text"))
                    self.assertEqual(str(app.helper_install_button["state"]), "normal")
                    self.assertEqual(errors, [])
                finally:
                    if not app._closed:
                        app._on_close()
        try:
            root.destroy()
        except tk.TclError:
            pass

    def test_update_button(self) -> None:
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Нет графического окружения для Tk: {exc}")
        root.withdraw()
        with tempfile.TemporaryDirectory(prefix="ath_gui_update_") as tmp:
            tmp_path = Path(tmp)
            fake_adb = tmp_path / ("adb.exe" if os.name == "nt" else "adb")
            fake_adb.write_bytes(b"fake")
            config_path = tmp_path / "settings.json"
            save_config(
                AppConfig(
                    adb_path=str(fake_adb),
                    device_serial="emulator-5554",
                    package_name="com.example.app",
                    project_path=str(tmp_path / "tested-repo"),
                ),
                config_path,
            )
            client = FakeClient()
            repo_path = str(tmp_path / "app")
            update_results = [
                UpdateResult(
                    repo_path=repo_path,
                    status="up_to_date",
                    branch="main",
                    upstream="origin/main",
                    old_commit=COMMIT,
                    new_commit=COMMIT,
                ),
                UpdateResult(
                    repo_path=repo_path,
                    status="updated",
                    branch="main",
                    upstream="origin/main",
                    old_commit=COMMIT,
                    new_commit="1234567890abcdef1234567890abcdef12345678",
                    commits=("1234567 update",),
                ),
            ]
            update_calls: list[None] = []
            restarts: list[str] = []
            infos: list[str] = []
            warnings: list[str] = []
            errors: list[str] = []

            def fake_update() -> UpdateResult:
                update_calls.append(None)
                return update_results.pop(0)

            def fake_restart(path: str) -> None:
                restarts.append(path)

            def record_error(title, message, **kwargs):
                errors.append(f"{title}: {message}")

            def record_warning(title, message, **kwargs):
                warnings.append(f"{title}: {message}")

            def record_info(title, message, **kwargs):
                infos.append(f"{title}: {message}")

            with (
                patch("android_test_helper.gui.messagebox.askyesno", return_value=True),
                patch("android_test_helper.gui.messagebox.showerror", side_effect=record_error),
                patch("android_test_helper.gui.messagebox.showwarning", side_effect=record_warning),
                patch("android_test_helper.gui.messagebox.showinfo", side_effect=record_info),
            ):
                app = AndroidTestHelperApp(
                    root,
                    config_path=config_path,
                    auto_refresh=False,
                    client_factory=lambda path: client,
                    git_reader=fake_git,
                    adb_finder=lambda: str(fake_adb),
                    update_runner=fake_update,
                    restart_runner=fake_restart,
                )
                try:
                    self.assertEqual(
                        app.update_button.cget("text"),
                        f"↻ Обновить приложение (версия {APP_VERSION})",
                    )

                    app._recording = True
                    app._on_update_clicked()
                    self.assertEqual(update_calls, [])
                    self.assertTrue(warnings and "Остановите запись" in warnings[-1])
                    app._recording = False

                    app._on_update_clicked()
                    self.assertTrue(
                        pump(
                            root,
                            lambda: len(update_calls) == 1 and not app._busy,
                        ),
                        f"message={app.message_label.cget('text')} errors={errors}",
                    )
                    self.assertIn("последняя версия", app.message_label.cget("text"))
                    self.assertIn("последняя версия", infos[-1])
                    self.assertEqual(restarts, [])
                    self.assertEqual(str(app.update_button["state"]), "normal")

                    with patch.object(app, "_on_close") as close:
                        app._on_update_clicked()
                        self.assertTrue(
                            pump(root, lambda: len(restarts) == 1),
                            f"message={app.message_label.cget('text')} errors={errors}",
                        )
                        close.assert_called_once()
                    self.assertEqual(restarts, [repo_path])
                    self.assertIn("Обновление установлено", app.message_label.cget("text"))
                    self.assertIn("1234567", app.message_label.cget("text"))
                    self.assertEqual(errors, [])
                finally:
                    if not app._closed:
                        app._on_close()
        try:
            root.destroy()
        except tk.TclError:
            pass

    def test_installed_update_available_flow(self) -> None:
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Нет графического окружения для Tk: {exc}")
        root.withdraw()
        with tempfile.TemporaryDirectory(prefix="ath_gui_release_") as tmp:
            tmp_path = Path(tmp)
            fake_adb = tmp_path / ("adb.exe" if os.name == "nt" else "adb")
            fake_adb.write_bytes(b"fake")
            config_path = tmp_path / "settings.json"
            config_path.write_text("{}", encoding="utf-8")
            client = FakeClient()
            repo_path = str(tmp_path / "installed-app")
            update_calls: list[None] = []
            apply_calls: list[str] = []
            restarts: list[str] = []
            infos: list[str] = []
            errors: list[str] = []

            def fake_update() -> UpdateResult:
                update_calls.append(None)
                return UpdateResult(
                    repo_path=repo_path,
                    status="available",
                    upstream="v0.2.0",
                    mode="release",
                    old_version=APP_VERSION,
                    new_version="0.2.0",
                    release_notes="Изменения в обновлении",
                )

            def fake_apply(path: str) -> None:
                apply_calls.append(path)

            def record_error(title, message, **kwargs):
                errors.append(f"{title}: {message}")

            def record_info(title, message, **kwargs):
                infos.append(f"{title}: {message}")

            with (
                patch("android_test_helper.gui.messagebox.askyesno", return_value=True),
                patch(
                    "android_test_helper.gui.messagebox.showerror",
                    side_effect=record_error,
                ),
                patch(
                    "android_test_helper.gui.messagebox.showinfo",
                    side_effect=record_info,
                ),
            ):
                app = AndroidTestHelperApp(
                    root,
                    config_path=config_path,
                    auto_refresh=False,
                    client_factory=lambda path: client,
                    adb_finder=lambda: str(fake_adb),
                    update_runner=fake_update,
                    restart_runner=lambda path: restarts.append(path),
                    apply_runner=fake_apply,
                )
                try:
                    with patch.object(app, "_on_close") as close:
                        app._on_update_clicked()
                        self.assertTrue(
                            pump(
                                root,
                                lambda: len(apply_calls) == 1 and close.called,
                            ),
                            f"message={app.message_label.cget('text')} errors={errors}",
                        )
                        self.assertEqual(update_calls, [None])
                        self.assertEqual(apply_calls, [repo_path])
                        self.assertEqual(restarts, [])
                        self.assertEqual(errors, [])
                        self.assertIn(
                            "Запуск установки обновления",
                            app.message_label.cget("text"),
                        )
                        close.assert_called_once()
                finally:
                    if not app._closed:
                        app._on_close()
        try:
            root.destroy()
        except tk.TclError:
            pass


if __name__ == "__main__":
    unittest.main()
