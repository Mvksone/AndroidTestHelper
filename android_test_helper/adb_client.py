"""Тонкая обёртка над adb."""

from __future__ import annotations

import re
import subprocess
from typing import Sequence

from .adb_parsing import (
    parse_devices,
    parse_getevent_capabilities,
    parse_package_dump,
    parse_packages,
    parse_surface_orientation,
    parse_wm_size,
)
from .helper_client import HELPER_PACKAGE, HELPER_SERVICE
from .models import AndroidInfo, AppInfo, Device, DisplayInfo, TouchConfig
from .screen_context import parse_activity_from_dumpsys
from .utils import hidden_subprocess_kwargs

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_PACKAGE_RE = re.compile(r"^[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)+$")


class AdbError(RuntimeError):
    """Ошибка выполнения команды adb с понятным пользователю текстом."""


def _friendly_error(stderr: str, fallback: str) -> str:
    text = " ".join(stderr.strip().split())
    if not text:
        return fallback
    lowered = text.lower()
    if "no devices/emulators found" in lowered:
        return "Подключённое устройство или эмулятор не найдены."
    if "device offline" in lowered:
        return "Устройство отключено или недоступно (offline)."
    if "device unauthorized" in lowered:
        return "Устройство не авторизовано для отладки по USB."
    if "device not found" in lowered:
        return "Устройство не найдено. Проверьте, что эмулятор запущен."
    return text


class AdbClient:
    def __init__(
        self,
        adb_path: str,
        timeout: float = 15.0,
        popen_factory=subprocess.Popen,
    ) -> None:
        self.adb_path = str(adb_path)
        self.timeout = timeout
        self._popen_factory = popen_factory

    # ------------------------------------------------------------------ базовые вызовы
    def _base_command(self, args: Sequence[str], serial: str | None) -> list[str]:
        command = [self.adb_path]
        if serial:
            command.extend(["-s", serial])
        command.extend(args)
        return command

    def _run_bytes(self, args: Sequence[str], serial: str | None = None, timeout: float | None = None) -> bytes:
        command = self._base_command(args, serial)
        try:
            completed = subprocess.run(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=self.timeout if timeout is None else timeout,
                **hidden_subprocess_kwargs(),
            )
        except FileNotFoundError as exc:
            raise AdbError(f"adb не найден по пути: {self.adb_path}") from exc
        except subprocess.TimeoutExpired as exc:
            raise AdbError(f"Команда adb не ответила за {int(timeout or self.timeout)} с.") from exc
        except OSError as exc:
            raise AdbError(f"Не удалось запустить adb: {exc}") from exc
        if completed.returncode != 0:
            stderr = completed.stderr.decode("utf-8", errors="replace")
            fallback = f"adb завершился с кодом {completed.returncode}."
            raise AdbError(_friendly_error(stderr, fallback))
        return completed.stdout or b""

    def _run_text(self, args: Sequence[str], serial: str | None = None, timeout: float | None = None) -> str:
        return self._run_bytes(args, serial=serial, timeout=timeout).decode("utf-8", errors="replace")

    def _shell(self, *args: str, serial: str, timeout: float | None = None) -> str:
        return self._run_text(["shell", *args], serial=serial, timeout=timeout)

    # ------------------------------------------------------------------ устройства
    def list_devices(self) -> list[Device]:
        return parse_devices(self._run_text(["devices", "-l"], timeout=10))

    def get_android_info(self, serial: str) -> AndroidInfo:
        version = self._shell("getprop", "ro.build.version.release", serial=serial).strip()
        api_level = self._shell("getprop", "ro.build.version.sdk", serial=serial).strip()
        model = self._shell("getprop", "ro.product.model", serial=serial).strip()
        if not version and not api_level:
            raise AdbError("Не удалось определить версию Android на устройстве.")
        return AndroidInfo(version=version, api_level=api_level, model=model)

    def list_packages(self, serial: str) -> list[str]:
        return parse_packages(self._shell("pm", "list", "packages", "-3", serial=serial))

    def get_app_info(self, serial: str, package: str) -> AppInfo:
        package = package.strip()
        if not _PACKAGE_RE.match(package):
            raise AdbError(
                f"Некорректное имя пакета: «{package}». Ожидается формат com.example.app."
            )
        output = self._shell("dumpsys", "package", package, serial=serial)
        try:
            return parse_package_dump(output, package)
        except ValueError as exc:
            raise AdbError(str(exc)) from exc

    # ------------------------------------------------------------------ экран и ввод
    def get_display_info(self, serial: str) -> DisplayInfo:
        size_output = self._shell("wm", "size", serial=serial)
        size = parse_wm_size(size_output)
        if size is None:
            raise AdbError("Не удалось определить разрешение экрана (wm size).")
        rotation = parse_surface_orientation(self._shell("dumpsys", "input", serial=serial, timeout=30))
        return DisplayInfo(natural_width=size[0], natural_height=size[1], rotation=rotation)

    def get_foreground_activity(self, serial: str, package: str = "") -> str:
        """Определить текущую Activity через ``dumpsys activity``."""
        output = self._shell(
            "dumpsys", "activity", "activities", serial=serial, timeout=12
        )
        return parse_activity_from_dumpsys(output, package)

    def get_touch_config(self, serial: str) -> TouchConfig | None:
        output = self._shell("getevent", "-p", serial=serial)
        return parse_getevent_capabilities(output)

    def screencap_png(self, serial: str) -> bytes:
        data = self._run_bytes(["exec-out", "screencap", "-p"], serial=serial, timeout=25)
        if not data.startswith(PNG_SIGNATURE):
            raise AdbError("Команда screencap вернула данные не в формате PNG.")
        return data

    def dump_ui_hierarchy(self, serial: str, timeout: float = 12.0) -> str:
        """Снять иерархию интерфейса через UIAutomator и вернуть XML."""
        remote = "/sdcard/ath_ui_dump.xml"
        self._shell("uiautomator", "dump", remote, serial=serial, timeout=timeout)
        xml = self._shell("cat", remote, serial=serial, timeout=timeout)
        if not xml.strip():
            raise AdbError("UIAutomator вернул пустую иерархию интерфейса.")
        return xml

    def install_apk(self, serial: str, apk_path: str) -> str:
        """Установить или обновить APK на устройстве."""
        return self._run_text(["install", "-r", str(apk_path)], serial=serial, timeout=120)

    def enable_helper_service(self, serial: str) -> None:
        """Включить AccessibilityService помощника, сохранив другие службы."""
        current = self._shell(
            "settings",
            "get",
            "secure",
            "enabled_accessibility_services",
            serial=serial,
            timeout=10,
        ).strip()
        if current.lower() in ("", "null", "none"):
            current = ""
        services = [item.strip() for item in current.split(":") if item.strip()]
        if not any(item.startswith(f"{HELPER_PACKAGE}/") for item in services):
            services.append(HELPER_SERVICE)
        self._shell(
            "settings",
            "put",
            "secure",
            "enabled_accessibility_services",
            ":".join(services),
            serial=serial,
            timeout=10,
        )
        self._shell(
            "settings",
            "put",
            "secure",
            "accessibility_enabled",
            "1",
            serial=serial,
            timeout=10,
        )

    # Псевдоним на случай использования из другого кода.
    def get_ui_hierarchy(self, serial: str, timeout: float = 12.0) -> str:
        return self.dump_ui_hierarchy(serial, timeout=timeout)

    def start_logcat(self, serial: str) -> subprocess.Popen:
        """Запустить поток logcat с метками времени (с текущего момента)."""
        command = self._base_command(
            ["shell", "logcat", "-v", "threadtime", "-T", "1"], serial
        )
        try:
            return self._popen_factory(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                **hidden_subprocess_kwargs(),
            )
        except FileNotFoundError as exc:
            raise AdbError(f"adb не найден по пути: {self.adb_path}") from exc
        except OSError as exc:
            raise AdbError(f"Не удалось запустить logcat: {exc}") from exc

    def start_uiautomator_events(self, serial: str) -> subprocess.Popen:
        """Запустить поток accessibility-событий ``uiautomator events``."""
        command = self._base_command(["shell", "uiautomator", "events"], serial)
        try:
            return self._popen_factory(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                **hidden_subprocess_kwargs(),
            )
        except FileNotFoundError as exc:
            raise AdbError(f"adb не найден по пути: {self.adb_path}") from exc
        except OSError as exc:
            raise AdbError(f"Не удалось запустить uiautomator events: {exc}") from exc

    def start_getevent(self, serial: str) -> subprocess.Popen:
        # Принудительный PTY переводит stdout getevent в построчный режим:
        # без него клавиши (Back/Home/громкость) копятся в буфере adb и
        # приходят с задержкой в несколько секунд.
        command = self._base_command(["shell", "-t", "-t", "getevent", "-lt"], serial)
        try:
            return self._popen_factory(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                **hidden_subprocess_kwargs(),
            )
        except FileNotFoundError as exc:
            raise AdbError(f"adb не найден по пути: {self.adb_path}") from exc
        except OSError as exc:
            raise AdbError(f"Не удалось запустить получение событий getevent: {exc}") from exc

    def create_helper_client(self, serial: str):
        """Клиент отдельного APK-помощника; подключается в фоне, если он есть."""
        from .helper_client import HelperClient

        return HelperClient(self.adb_path, serial)
